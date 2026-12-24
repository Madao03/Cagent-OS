/** M01-T03, retaining the Goal 00 and M01-T01 checks. From the project root, run against a disposable offline 04D service only. */
'use strict';

const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { randomInt } = require('node:crypto');
const { once } = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { chromium } = require('playwright');

let stage = 'start temporary server';
const PLTR='NASDAQ:PLTR';
const MU = 'NASDAQ:MU', NVDA = 'NASDAQ:NVDA', SPOT = 'OKX:BTC-USDT';
const same = 'NYSE:MU';
const ZZTEST = 'NASDAQ:ZZTEST', privateLabel = '独立测试目录外';
const directory=[
  ['AAPL','苹果','Apple'],
  ['MSFT','微软','Microsoft'],
  ['TSLA','特斯拉','Tesla'],
  ['AVGO','博通','Broadcom']
];
const ids=[PLTR, ...directory.map(([key])=>'NASDAQ:'+key)];
const symbolPattern=/^[A-Z0-9][A-Z0-9._-]*:[A-Z0-9][A-Z0-9._/-]*$/;
const exact=(rows,ticker)=> rows.filter(code=>code.split(':')[1]===ticker);
const includes=(rows,id)=>assert(rows.includes(id),'missing '+id);
const customGroup='软件研究';

async function newMember(browser, url, code, mobile, reentry=false) {
  const context = await browser.newContext({
    viewport: mobile ? { width: 390, height: 860 } : { width: 1440, height: 960 },
    isMobile: mobile, hasTouch: mobile, serviceWorkers: 'block'
  });
  const errors = [], writes = [], origin = new URL(url).origin;
  await context.routeWebSocket('**/*', socket => { errors.push('socket'); socket.close(); });
  await context.route('**/*', route => {
    const req = route.request(), target = new URL(req.url());
    if (target.origin === origin && !target.pathname.includes('/demo/')) {
      if (req.method() === 'GET') return route.continue();
      if (req.method() === 'POST') {
        if (target.pathname === '/api/v1/auth/register') return route.continue();
        if (reentry && ['/api/v1/auth/login','/api/v1/auth/logout'].includes(target.pathname)) return route.continue();
        if (reentry && target.pathname === '/api/v2/research/desk/actions' && req.postDataJSON().action === 'unwatch') {
          writes.push('remove '+req.postDataJSON().instrument);
          return route.continue();
        }
        if (target.pathname === '/api/v2/research/desk/actions' && req.postDataJSON().action === 'watch') {
          writes.push(req.postDataJSON().instrument);
          return route.continue();
        }
      }
    }
    errors.push('unexpected request');
    return route.abort();
  });
  const page = await context.newPage();
  context.on('page', () => errors.push('popup'));
  page.on('pageerror', () => errors.push('page error'));
  page.setDefaultTimeout(10000);
  const field = name => page.locator('#action-form input[name="' + name + '"]');
  const symbol = field('instrument'), label = field('label'), group = field('group_name');
  const dialog = page.locator('#dialog'), submit = page.locator('#action-form [type=submit]');
  const option = id => dialog.locator('[role=option][data-symbol="' + id + '"]:visible');
  const idle = () => page.waitForFunction(() => !document.body.hasAttribute('aria-busy'));
  async function loaded() {
    await page.locator('#app').waitFor();
    await page.waitForFunction(() => board?.g1?.offline && board.g2?.strategy);
    await idle();
    assert.deepEqual(errors, []);
  }
  async function addFields() {
    const fields = await dialog.locator('input:visible, select:visible, textarea:visible')
      .evaluateAll(nodes=>nodes.map(n=>n.name).sort());
    assert.deepEqual(fields, ['group_name','instrument']);
    assert.equal(await dialog.locator('input[name=label]:visible').count(),0);
    assert(!(await dialog.innerText()).includes('手填市场:代码和名称'));
  }
  async function edit(id,alias) {
    const menu=page.locator('.g-tracks .m-row-tools[data-row="'+id+'"]');
    if(!await menu.evaluate(n=>n.open))await menu.locator('summary').click();
    await menu.locator('[data-do=watch][data-symbol="'+id+'"]').click();
    await idle();
    assert.equal(await symbol.inputValue(),id);
    assert(await symbol.evaluate(n=>n.readOnly));
    await label.waitFor();
    const before=(await watches()).find(w=>w.instrument===id);
    assert(before);
    assert.equal(await label.inputValue(),before.label);
    assert.equal(await group.inputValue(),before.group_name);
    await label.fill(alias);
    await save();
    const after=(await watches()).find(w=>w.instrument===id);
    assert.deepEqual(after,{...before,label:alias});
  }
  async function open(first = false) {
    await page.locator(first ? '#m-start [data-do=watch]' : '#g1 .m-add[data-do=watch]').click();
    await symbol.waitFor();
    await idle();
    assert.equal(await symbol.inputValue(), '');
    await addFields();
  }
  async function cancel() {
    await page.locator('#action-form .actions [data-do=close]').click();
    await dialog.waitFor({state: 'hidden'});
    await idle();
  }
  async function search(query, id) {
    await symbol.fill(query);
    await option(id).waitFor({ timeout: 2500 });
    const all = await dialog.locator('[role=option][data-symbol]:visible')
      .evaluateAll(rows => rows.map(row => row.dataset.symbol));
    assert.equal(new Set(all).size, all.length);
    assert(all.every(s => symbolPattern.test(s)&&!s.startsWith('CASH:')));
    assert(await page.evaluate(() => ['html', '#dialog'].every(selector => {
      const el = document.querySelector(selector);
      return el.scrollWidth <= el.clientWidth + 1;
    })));
    return all;
  }
  async function chosen(id) {
    await idle();
    assert(await dialog.isVisible());
    assert.equal(await symbol.inputValue(), id);
    await addFields();
    assert.equal(await group.inputValue(), '我的自选');
  }
  async function save() {
    await submit.click();
    await dialog.waitFor({ state: 'hidden' });
    await idle();
  }
  async function reload() { await page.reload(); await loaded(); }
  const watches = () => page.evaluate(() => board.watchlist);
  const interests = () => page.evaluate(() => ({
    lots: board.g1.book.positions, plans: board.g1.plan, alerts: board.g2.strategy_alerts,
    edition: board.g2.strategy.edition, config: board.g2.strategy.config
  }));
  await page.goto(url);
  await page.locator('[data-member-mode=register]').click();
  const pin = String(randomInt(100000, 1000000));
  const values = { invitation_code: code, username: mobile ? 'ticker.beta' : 'ticker.alpha', pin, repeat: pin };
  for (const [name, value] of Object.entries(values)) {
    await page.locator('#member-auth [name=' + name + ']').fill(value);
  }
  await page.locator('#member-auth [type=submit]').click();
  await loaded();
  assert.deepEqual(await watches(), []);
  const loginHere = async target => {
    const form = target.page.locator('#member-auth');
    await form.waitFor();
    await target.page.locator('[data-member-mode=login]').click();
    await form.locator('[name=username]').fill(values.username);
    await form.locator('[name=pin]').fill(pin);
    await form.locator('[type=submit]').click();
    await target.loaded();
  };
  return { loginHere, loaded, page, errors, writes, watches, interests, symbol, label, group, submit, dialog, option,
    idle, open, cancel, search, chosen, save, reload, addFields, edit };
}

// PLTR is outside the original twelve references. Keep the old two-member
// fixture and fail if suggested rows are only available on one surface.
async function verifyPltr(browser, url, codes) {
  stage='PLTR sign-in';
  const [a,b]=await Promise.all(codes.map((c,i)=>newMember(browser,url,c,i===1,true)));
  const before=await a.interests(), other=await b.interests();
  await theme(a,'dark');
  await a.open(true);
  for (const q of ['pltr','PLTR','  PlTr  ','Palantir']) {
    stage='Today '+q.trim()+' resolves to NASDAQ:PLTR';
    const rows=await a.search(q,PLTR);
    assert.equal(rows[0],PLTR,'should prioritize exact ticker / company');
    const option=await a.option(PLTR).innerText();
    assert.match(option,/Palantir/i);
    assert.match(option,/NASDAQ/);
    if(q==='pltr')await photo(a,'pltr-search-desktop',codes);
  }
  assert.deepEqual(a.writes,[]);
  await a.option(PLTR).click();
  await a.chosen(PLTR);
  await a.cancel();
  assert.deepEqual(a.writes,[]);
  console.log('PASS pltr, PLTR, PlTr and Palantir display the same NASDAQ listing, click and cancel');
  stage='unqualified PLTR keyboard selection, custom group, single write';
  await a.open();
  await a.group.fill(customGroup);
  const pltrRows=await a.search('pltr',PLTR);
  if (pltrRows.length>1) {
    await a.symbol.press('Enter');
    assert.equal(await a.symbol.inputValue(),'pltr');
    assert.deepEqual(a.writes,[]);
    await a.symbol.press('ArrowDown');
    assert.equal(await a.option(PLTR).getAttribute('aria-selected'),'true');
  }
  await a.symbol.press('Enter');
  await a.idle();
  assert(await a.dialog.isVisible());
  assert.equal(await a.symbol.inputValue(),PLTR);
  assert.equal(await a.group.inputValue(),customGroup);
  await a.addFields();
  assert.deepEqual(a.writes,[]);
  await photo(a,'pltr-selected-desktop',codes);
  await a.symbol.press('Enter');
  await a.dialog.waitFor({state:'hidden'});
  await a.idle();await a.reload();
  const [watch]=await a.watches();
  assert.equal(watch.instrument,PLTR);
  assert.equal(watch.group_name,customGroup);
  assert.match(watch.label,/Palantir/i);
  assert.deepEqual(a.writes,[PLTR]);
  assert.deepEqual(await a.watches(),[watch]);
  await assertNotTracked(a);
  console.log('PASS keyboard selection, second Enter confirms PLTR, automatic company name and custom group survive refresh');
  stage='PLTR duplicate by short code';
  await a.open();
  assert.equal((await a.search('pLtR',PLTR)).filter(item=>item===PLTR).length,1);
  await a.option(PLTR).click();
  if(await a.submit.isEnabled()) await a.submit.click();
  await a.idle();
  if(await a.dialog.isVisible()) await a.cancel();
  await a.reload();
  assert.deepEqual(await a.watches(),[watch]);
  assert.deepEqual(a.writes,[PLTR]);
  console.log('PASS duplicate short code cannot overwrite original group');
  stage='research vs today PLTR';
  await study(a);
  for(const q of ['pltr','PLTR','  PlTr  ','Palantir']){
    const matches=await researchOptions(a,q);
    assert.equal(matches[0],PLTR);
  }
  await researchOptions(a,'pltr');
  const options=await researchOptions(a,'pltr');
  if(options.length>1)await a.page.selectOption('#r-instrument',PLTR);
  else await a.page.locator('#r-search').press('Enter');
  await a.idle();
  const title=await a.page.locator('.r-title h2').innerText();
  assert.match(title,/Palantir/i);
  assert.match(title,/NASDAQ:PLTR/);
  await assertNotTracked(a);
  console.log('PASS Research shares unqualified ticker and company search without opening a position');
  stage='phone fresh member two fields and PLTR tap';
  await b.reload();
  assert.deepEqual(await b.watches(),[]);
  await b.page.setViewportSize({width:320,height:820});
  await theme(b,'light');
  await b.open(true);
  await b.search('PlTr',PLTR);
  await layout(b,'light');
  await photo(b,'pltr-search-320',codes);
  await b.option(PLTR).tap();
  await b.chosen(PLTR);
  await layout(b,'light');
  assert.equal(await b.dialog.locator('#watch-groups option').evaluateAll((nodes,group)=>nodes.some(n=>n.value===group),customGroup),false);
  await b.cancel();
  assert.deepEqual(b.writes,[]);
  await assertNotTracked(b);
  console.log('PASS phone ticker search plus group only, no private groups shared');
  stage='unknown short ticker never silently binds to a venue';
  await b.open();
  await b.symbol.fill('zztest');
  const choices=await b.dialog.locator('[role=option][data-symbol]:visible')
    .evaluateAll(nodes=>nodes.map(n=>n.dataset.symbol));
  assert(choices.length>=2&&choices.every(s=>s.endsWith(':ZZTEST')),'show possible markets explicitly');
  assert.equal(new Set(choices).size,choices.length);
  await b.symbol.press('Enter');await b.idle();
  assert(await b.dialog.isVisible());
  assert.equal((await b.symbol.inputValue()).toUpperCase(),'ZZTEST');
  assert.deepEqual(b.writes,[]);
  await b.option(choices[0]).tap();await b.chosen(choices[0]);
  await b.cancel();
  await b.open();
  await absent(b,'从未存在的标的名称');
  await b.cancel();
  assert.deepEqual(await b.watches(),[]);
  assert.deepEqual(await a.interests(),before);
  assert.deepEqual(await b.interests(),other);
  assert.deepEqual([...a.errors,...b.errors],[]);
  console.log('PASS unknown short ticker needs a deliberate exchange choice, unknown Chinese name never guessed');
}

async function verify(browser, url, codes) {
  stage = 'independent fresh desktop and mobile accounts';
  const [a,b] = await Promise.all(codes.map((code,i) => newMember(browser,url,code,i === 1)));
  const aBefore = await a.interests(), bBefore = await b.interests();
  console.log('PASS two empty 04D accounts on local service');
  stage = 'MU autocomplete must offer NASDAQ:MU in Today';
  await a.open(true);
  await a.search('MU', MU);
  await a.option(MU).click();
  await a.chosen(MU);
  assert.deepEqual(a.writes, []);

  stage = 'MU save and reload';
  await a.save();
  await a.reload();
  const [saved]=await a.watches();
  assert.match(saved.label,/美光|Micron/i);
  assert.deepEqual(await a.watches(), [{instrument:MU, label:saved.label, group_name:'我的自选'}]);
  assert.deepEqual(a.writes, [MU]);
  console.log('PASS MU click fills symbol and name, saves once and survives refresh');

  stage = 'Chinese and lowercase NVDA, keyboard selection, cancel';
  await a.open();
  await a.search('英伟达', NVDA);
  await a.search('nvda', NVDA);
  for (const key of ['ArrowDown', 'ArrowUp', 'ArrowDown', 'Enter']) await a.page.keyboard.press(key);
  await a.chosen(NVDA);
  await a.cancel();
  assert.deepEqual(a.writes, [MU]);
  console.log('PASS Chinese and lowercase NVDA, keyboard selection without submit, cancel');

  stage = 'duplicate canonical symbol';
  await a.open();
  await a.symbol.fill('nasdaq:mu');
  await a.addFields();
  if (await a.submit.isEnabled()) await a.submit.click();
  await a.idle();
  if (await a.dialog.isVisible()) await a.cancel();
  await a.reload();
  assert.deepEqual(await a.watches(), [saved]);
  assert.deepEqual(a.writes, [MU]);
  console.log('PASS duplicate symbol cannot create or overwrite a watch');

  stage = 'explicit unknown symbol and custom name';
  await a.open();
  await a.symbol.fill(ZZTEST);
  await a.group.fill('研究样本');
  await a.cancel();
  assert.deepEqual(a.writes, [MU]);
  await a.open();
  await a.symbol.fill(ZZTEST);
  await a.group.fill('研究样本');
  await a.save();
  await a.reload();
  const initial=(await a.watches()).find(w=>w.instrument===ZZTEST);
  assert.equal(initial.group_name,'研究样本');
  assert.match(initial.label,/ZZTEST/i);
  assert.deepEqual(a.writes,[MU, ZZTEST]);
  await a.edit(ZZTEST,privateLabel);
  await a.reload();
  const records = await a.watches();
  assert.equal(records.length, 2);
  assert.deepEqual(records.find(w => w.instrument === ZZTEST),
    { instrument: ZZTEST, label: privateLabel, group_name: '研究样本' });
  assert.deepEqual(a.writes, [MU, ZZTEST, ZZTEST]);
  console.log('PASS unlisted NASDAQ:ZZTEST manual entry, cancellation, persistence');

  stage = 'account isolation, 390px spot and ETF selection';
  await b.reload();
  assert.deepEqual(await b.watches(), []);
  assert(!await b.page.evaluate(text => JSON.stringify(board).includes(text), privateLabel));
  await b.open();
  const btc=await b.search('BTC',SPOT);
  const stock=btc.find(s=>s.endsWith(':BTC')&&s!==SPOT);
  assert(stock,'also show listed equity BTC; spot is not a unique choice');
  assert(btc.includes('OKX:BTC-USDT-SWAP'),'listed swaps appear separately');
  assert.match(await b.option('OKX:BTC-USDT-SWAP').innerText(),/永续/);
  assert.match(await b.option(SPOT).innerText(),/现货/);
  assert.match(await b.option(SPOT).innerText(),/比特币|BTC|Bitcoin/i);
  await b.symbol.press('Enter');await b.idle();
  assert.equal(await b.symbol.inputValue(),'BTC');
  assert(await b.dialog.isVisible());
  assert.deepEqual(b.writes,[]);
  await photo(b,'btc-choose-venue',codes);
  await b.option(SPOT).click();
  await b.chosen(SPOT);
  await b.cancel();
  await b.open();
  await b.symbol.fill('ZZTEST');
  await b.symbol.press('Tab');
  assert(!(await b.dialog.innerText()).includes(privateLabel));
  await b.cancel();
  assert.deepEqual(b.writes, []);
  assert.deepEqual(await b.watches(), []);
  assert.deepEqual(await a.interests(), aBefore);
  assert.deepEqual(await b.interests(), bBefore);
  assert.deepEqual([...a.errors,...b.errors], []);
  console.log('PASS listed ETF and spot share BTC with no implicit selection, no cross-account state, positions/plans/alerts/daily rules unchanged');
}

// No screenshots are written by default. An explicit output directory must already exist.
// The only screenshots here are of the watch dialog, before any personal alias is entered.
async function photo(member, name, codes) {
  const out = process.env.TICKER_SCREEN_DIR;
  if (!out) return;
  const { dialog } = member;
  const text = await dialog.innerText();
  assert(!codes.some(x => text.includes(x)));
  assert(!/ticker\.(alpha|beta)|邀请码|PIN|Token|密码/i.test(text));
  assert.equal(await dialog.locator('input[type=password], input[name=pin], input[name=username]').count(),0);
  await dialog.screenshot({path: path.join(out, name + '.png'), animations:'disabled'});
}
async function layout(member, theme) {
  const dimensions = await member.page.evaluate(() => ({
    theme: document.documentElement.dataset.paperTheme,
    overflow: [...document.querySelectorAll('html, #dialog, #action-form, #watch-options, #watch-options [role=option]')]
      .filter(x => x.clientWidth && x.scrollWidth > x.clientWidth + 1).map(x=>x.id||x.tagName)
  }));
  assert.equal(dimensions.theme, theme);
  assert.deepEqual(dimensions.overflow, []);
}
async function theme(member, mode) {
  const get = () => member.page.evaluate(() => document.documentElement.dataset.paperTheme);
  if ((await get()) !== mode) await member.page.locator('[data-paper-toggle]').click();
  assert.equal(await get(), mode);
}
async function absent(member, query) {
  await member.symbol.fill(query);
  await member.page.waitForFunction(() => {
    const f = document.getElementById('action-form');
    return f && f.querySelector('[role=status]:not([hidden])') &&
      !f.querySelector('[role=option]');
  }, null, {timeout:2000});
  assert.equal(await member.symbol.getAttribute('aria-expanded'),'false');
}

async function verifyExtra(browser, url, codes) {
  const privateLabel = '硅片 <b>甲</b> & "阵列"';
  stage = 'independent disposable desktop and touch contexts';
  const [a,b] = await Promise.all(codes.map((code,i) => newMember(browser,url,code,i === 1)));
  const aBefore = await a.interests(), bBefore = await b.interests();

  stage = 'MU desktop dropdown and Escape';
  await theme(a,'dark');
  await a.open(true);
  assert.deepEqual(exact(await a.search('MU', MU),'MU'),[MU]);
  await a.symbol.press('ArrowDown');
  assert.equal(await a.option(MU).getAttribute('aria-selected'),'true');
  await layout(a,'dark');
  await photo(a,'ticker-mu-dark',codes);
  await a.symbol.press('Escape');
  assert(await a.dialog.isVisible());
  assert.equal(await a.symbol.getAttribute('aria-expanded'),'false');
  assert.equal(await a.symbol.getAttribute('aria-activedescendant'),null);
  assert.equal(await a.option(MU).count(),0);
  assert.deepEqual(a.writes,[]);
  console.log('PASS MU arrow highlights first candidate, Escape closes only the list');

  stage = 'Enter and replace selection, preserve the selected group';
  const nvdaRows=await a.search('nvda', NVDA);
  if(nvdaRows.length>1)await a.symbol.press('ArrowDown');
  await a.symbol.press('Enter');
  await a.chosen(NVDA);
  await a.group.fill(customGroup);
  await a.search('Micron', MU);
  assert.match(await a.option(MU).innerText(),/美光|Micron/i);
  await a.option(MU).click();
  assert.equal(await a.symbol.inputValue(),MU);
  assert.equal(await a.group.inputValue(),customGroup);
  assert.deepEqual(a.writes,[]);
  await a.symbol.fill(ZZTEST);
  assert.equal(await a.group.inputValue(),customGroup);
  await a.cancel();
  console.log('PASS Enter confirms an explicit ticker; replacing selection keeps the chosen group');

  stage = 'real tap, mobile width 320, light and dark';
  await b.page.setViewportSize({width:320,height:860});
  for (const mode of ['light','dark']) {
    await theme(b,mode);
    await b.open(true);
    await b.search('英伟达',NVDA);
    await layout(b,mode);
    await photo(b,'ticker-nvda-320-'+mode,codes);
    await b.option(NVDA).tap();
    await b.chosen(NVDA);
    await layout(b,mode);
    await photo(b,'ticker-selected-320-'+mode,codes);
    await b.cancel();
    assert.deepEqual(b.writes,[]);
  }
  console.log('PASS 320px light and dark touch selection, no horizontal overflow or unintended save');

  stage = 'personal alias lookup and dedup on a built-in symbol';
  await a.open();
  await a.search('美光',MU);
  await a.option(MU).click();
  const alias = '本人存储观察';
  await a.save();
  await a.edit(MU,alias);
  await a.reload();
  await a.open();
  assert.deepEqual(await a.search(alias,MU),[MU]);
  await a.cancel();
  console.log('PASS custom name finds a built-in symbol exactly once');

  stage = 'escaping, explicit symbol with duplicate ticker';
  await a.open();
  await a.symbol.fill(same);
  await a.save();
  await a.edit(same,privateLabel);
  await a.reload();
  await a.open();
  includes(await a.search('硅片',same),same);
  assert((await a.option(same).innerText()).includes(privateLabel));
  assert.equal(await a.option(same).locator('b').count(),0);
  console.log('PASS custom label with angle brackets, quotes and ampersand stays plain text');

  stage = 'ambiguous MU, explicit keyboard navigation and no silent binding';
  assert.deepEqual(exact(await a.search('MU',MU),'MU').sort(),[MU,same].sort());
  assert.equal(await a.symbol.getAttribute('aria-activedescendant'),null);
  await a.symbol.press('Enter');
  assert(await a.dialog.isVisible());
  assert.equal(await a.symbol.inputValue(),'MU');
  await a.addFields();
  assert.equal(await a.symbol.getAttribute('aria-expanded'),'true');
  await a.symbol.press('ArrowUp');
  const focused = a.dialog.locator('[role=option][aria-selected=true]');
  const choice = await focused.getAttribute('data-symbol');
  assert([MU,same].includes(choice));
  await a.symbol.press('Enter');
  assert.equal(await a.symbol.inputValue(),choice);
  assert.equal(await a.symbol.getAttribute('aria-expanded'),'false');
  await a.cancel();
  assert.deepEqual(a.writes,[MU,MU,same,same]);
  console.log('PASS Enter on ambiguous MU leaves it unbound; deliberate selection resolves venue');

  stage = 'second member cannot find first member custom symbols or labels';
  await b.reload();
  assert.deepEqual(await b.watches(),[]);
  await b.open();
  await absent(b,alias);
  await absent(b,'仅甲');
  assert.deepEqual(exact(await b.search('MU',MU),'MU'),[MU]);
  assert(!(await b.dialog.innerText()).includes(alias));
  await b.cancel();
  assert.deepEqual(b.writes,[]);
  assert.deepEqual(await a.interests(), aBefore);
  assert.deepEqual(await b.interests(), bBefore);
  assert.deepEqual([...a.errors,...b.errors], []);
  console.log('PASS per-member suggestions, no portfolio or alert mutations, local service only');
}

// The view layer may add detail, but both distinct warnings must remain visible.
const assertDirectoryOnly = text => {
  assert.match(text,/仅目录/);
  assert.match(text,/未接入行情/);
};
async function nav(m,key){
  await m.page.locator('nav:visible [data-key="'+key+'"]:visible').first().click();
  await m.idle();
}
async function study(m) {
  await nav(m,'tasks');
  await m.page.locator('#r-search').waitFor();
}
async function researchOptions(m,query){
  await m.page.locator('#r-search').fill(query);
  const rows=await m.page.locator('#r-instrument option').evaluateAll(nodes=>nodes.map(n=>n.value).filter(Boolean));
  assert.equal(new Set(rows).size,rows.length);
  return rows;
}
async function assertNotTracked(m){
  const facts=await m.page.evaluate(ids=>({
    quotes:ids.filter(id=>Object.hasOwn(board.g1.quotes,id)),
    positions:board.g1.book.positions.length, plans:board.g1.plan.plans.length,
    tasks:board.items.length, memory:board.g3.memory?.items?.length||0,
    signals:board.g2.strategy.latest.signals.filter(s=>ids.includes(s.instrument)).length,
    pool:board.g2.strategy.latest.members.filter(id=>ids.includes(id)).length,
    report:board.g2.strategy_alerts.filter(s=>ids.includes(s.instrument)).length
  }),ids);
  assert.deepEqual(facts,{quotes:[],positions:0,plans:0,tasks:0,memory:0,signals:0,pool:0,report:0});
  assert.equal(await m.page.locator('iframe[src*="tradingview"]').count(),0);
  assert.deepEqual(m.errors,[]);
}
async function assertPreview(m,id,cn){
  const p=m.page;
  await m.idle();
  assert.equal(await p.inputValue('#r-instrument'),id);
  const title=await p.innerText('.r-title h2');
  assert(title.includes(id)&&title.includes(cn));
  assertDirectoryOnly(await p.locator('#r-instrument option:checked').textContent());
  assertDirectoryOnly(await p.locator('.r-title .r-label').innerText());
  assert.equal(await p.locator('#r-financial,#r-sankey,#r-period,[data-study=judge],[data-g1=plansFor]').count(),0);
  assert(await p.locator('#r-memory [data-study=topic]').isVisible());
  assert(await p.locator('.r-title [data-do=watch][data-symbol="'+id+'"]').isVisible());
  await assertNotTracked(m);
}
function keywords([ticker,cn,en]){
  return ['  '+cn+' ',' '+ticker.toLowerCase()+' ',en.toUpperCase(),en.toLowerCase(),'nasdaq:'+ticker.toLowerCase()];
}
async function verifyDirectory(browser,url,codes){
  const a=await newMember(browser,url,codes[0],false);
  const before=await a.interests();
  await assertNotTracked(a);
  await a.open(true);
  for (const row of directory) {
    const [ticker,cn]=row,id='NASDAQ:'+ticker;
    for (const query of keywords(row)) {
      stage='Today '+ticker+' keyword '+query+' resolves to '+id;
      includes(await a.search(query,id),id);
      const option=await a.option(id).innerText();
      assert(option.includes(cn)&&option.includes('NASDAQ'));
      assertDirectoryOnly(option);
      if (ticker==='AAPL'&&query.trim()==='苹果') {
        await photo(a,'m01-apple-directory',codes);
        await a.symbol.evaluate(input=>input.dispatchEvent(new KeyboardEvent('keydown',{
          key:'Enter',isComposing:true,bubbles:true,cancelable:true
        })));
        assert.equal(await a.symbol.inputValue(),query);
        await a.addFields();
      }
    }
    await a.symbol.press('Enter');
    await a.chosen(id);
  }
  assert.deepEqual(a.writes,[]);
  stage='venue and qualified prefix ambiguity';
  await a.search('NASDAQ:NVD','NASDAQ:NVDA');
  await a.symbol.press('Enter');
  assert.equal(await a.symbol.inputValue(),'NASDAQ:NVD');
  await a.addFields();
  const okx=await a.search('OKX', SPOT);
  includes(okx,'OKX:ETH-USDT');
  assert(okx.every(x=>x.startsWith('OKX:')));
  await a.symbol.fill('CASH:USD');
  assert.equal(await a.dialog.locator('[role=option]').count(),0);
  await a.symbol.fill('OKX:BTC-USDT-SWAP');
  assert.equal(await a.option(SPOT).count(),0);
  await a.cancel();
  console.log('PASS Today bilingual reference entries, trim, lowercase, directory-only labels, no invented products');
  stage='same search order in Today and Research';
  await a.open();
  // PLT now identifies a listed security. NVD is still a non-exact prefix.
  const matches=await a.search('NVD',NVDA);
  const firstNonPrefix=matches.findIndex(x=>!x.split(':')[1].startsWith('NVD'));
  if(firstNonPrefix>=0)assert(!matches.slice(firstNonPrefix).some(x=>x.split(':')[1].startsWith('NVD')));
  assert(new Set(matches.map(s=>s.split(':')[1]).filter(s=>s.startsWith('NVD'))).size>=2);
  await a.cancel();
  await study(a);
  const ranked=await researchOptions(a,'NVD');
  assert.deepEqual(ranked.slice(0,matches.length),matches);
  const venue=await researchOptions(a,'OKX');
  includes(venue,SPOT);includes(venue,'OKX:ETH-USDT');
  assert(venue.every(x=>x.startsWith('OKX:')));
  const originalTitle=await a.page.innerText('.r-title h2');
  const ambiguous=await researchOptions(a,'NASDAQ:NVD');
  assert(ambiguous.includes('NASDAQ:NVDA')&&ambiguous.includes('NASDAQ:NVD'));
  await a.page.locator('#r-search').press('Enter');
  await a.idle();
  assert.equal(await a.page.innerText('.r-title h2'),originalTitle);
  assert.equal(await a.page.inputValue('#r-instrument'),'');
  console.log('PASS venue-only search and qualified prefix do not silently choose a new symbol');
  assert.deepEqual(await researchOptions(a,'CASH:USD'),[]);
  assert.deepEqual(await a.interests(),before);
  assert.deepEqual(a.writes,[]);
  await assertNotTracked(a);
  console.log('PASS prefix order shared; cash excluded; no persistent action for searches');
}

async function verifyStudy(browser,url,codes){
  stage='research-only fresh registration';
  const a=await newMember(browser,url,codes[0],false,true);
  const before=await a.interests();
  await study(a);
  await assertNotTracked(a);
  for (const row of directory) {
    const [ticker,cn]=row,id='NASDAQ:'+ticker;
    for (const query of keywords(row)) {
      stage='Research '+ticker+' keyword '+query+' resolves to '+id;
      includes(await researchOptions(a,query),id);
    }
    await researchOptions(a,cn);
    assertDirectoryOnly(await a.page.locator('#r-instrument option[value="'+id+'"]').textContent());
    if (ticker==='AAPL') {
      const previous=await a.page.innerText('.r-title h2');
      await a.page.locator('#r-search').evaluate(input=>input.dispatchEvent(new KeyboardEvent('keydown',{
        key:'Enter',isComposing:true,bubbles:true,cancelable:true
      })));
      await a.idle();
      assert.equal(await a.page.innerText('.r-title h2'),previous);
    }
    const opts=await researchOptions(a,cn);
    if(opts.length===1)await a.page.locator('#r-search').press('Enter');else await a.page.selectOption('#r-instrument',id);
    stage='preview '+id+' must not unlock judgments, generate financials or create positions';
    await assertPreview(a,id,cn);
  }
  assert.deepEqual(await a.watches(),[]);
  assert.deepEqual(a.writes,[]);
  assert.deepEqual(await a.interests(),before);
  console.log('PASS Research bilingual directory; opening four references is read-only and unmonitored');
  stage='AAPL research preview -> add -> reload -> remove -> preview';
  await researchOptions(a,'Apple');
  await a.page.selectOption('#r-instrument','NASDAQ:AAPL');
  await assertPreview(a,'NASDAQ:AAPL','苹果');
  if(process.env.TICKER_SCREEN_DIR) await a.page.locator('.r-title').screenshot({
    path:path.join(process.env.TICKER_SCREEN_DIR, 'm01-research-preview.png')
  });
  await a.page.locator('.r-title [data-do=watch]').click();
  await a.idle();
  assert(await a.symbol.evaluate(input=>input.readOnly));
  await a.chosen('NASDAQ:AAPL');
  await a.save();
  await a.reload();
  const watches=await a.watches();
  assert.equal(watches.length,1);
  assert.equal(watches[0].instrument,'NASDAQ:AAPL');
  assert.match(watches[0].label,/苹果/);
  const quote=a.page.locator('.g-tracks .g-watch[data-symbol="NASDAQ:AAPL"]');
  assert.match(await quote.innerText(),/未覆盖|未接入行情/);
  assert.equal((await quote.locator('.m-num').first().innerText()).trim(),'—');
  await assertNotTracked(a);
  await a.page.locator('.rail-watch [data-do=hub-entity][data-symbol="NASDAQ:AAPL"]').click();
  await a.idle();
  assert(await a.page.locator('#r-memory [data-study=judge]').isVisible());
  await a.page.locator('.r-title [data-do=unwatch]').click();
  await a.save();
  await assertPreview(a,'NASDAQ:AAPL','苹果');
  await a.reload();
  assert.deepEqual(await a.watches(),[]);
  await assertNotTracked(a);
  assert.deepEqual(a.writes,['NASDAQ:AAPL','remove NASDAQ:AAPL']);
  assert.deepEqual(await a.interests(),before);
  console.log('PASS explicit watch alone unlocks research; removal restores preview; missing price stays unknown');
}

async function verifyScopes(browser,url,codes){
  stage='shared scope, two identities';
  const [a,b]=await Promise.all(codes.map((code,i)=>newMember(browser,url,code,i===1,true)));
  const before=await a.interests();
  const alias='独享苹果树<em>仅甲</em>';
  for(const [id,name] of [['NASDAQ:AAPL',alias],[same,'虚构同名公司'],['HKEX:00700','港股前导零']]){
    stage='save '+id+' then edit a private alias';
    await a.open();
    await a.symbol.fill(id.toLowerCase());
    await a.save();
    await a.edit(id,name);
  }
  await a.reload();
  assert.deepEqual((await a.watches()).map(w=>w.instrument).sort(),['NASDAQ:AAPL',same,'HKEX:00700'].sort());
  stage='alias and ambiguous keyboard search across both views';
  await a.open();
  assert.deepEqual(await a.search('独享苹果树','NASDAQ:AAPL'),['NASDAQ:AAPL']);
  assert.equal(await a.dialog.locator('[role=option] em').count(),0);
  includes(await a.search('00700','HKEX:00700'),'HKEX:00700');
  const matches=exact(await a.search('MU',MU),'MU');
  assert.deepEqual([...matches].sort(),[MU,same].sort());
  await a.symbol.press('Enter');
  assert.equal(await a.symbol.inputValue(),'MU');
  await a.cancel();
  await study(a);
  assert.deepEqual(await researchOptions(a,'独享苹果树'),['NASDAQ:AAPL']);
  includes(await researchOptions(a,'00700'),'HKEX:00700');
  assert.deepEqual(exact(await researchOptions(a,'MU'),'MU'),matches);
  await a.page.locator('#r-search').press('Enter');
  await a.idle();
  assert.equal(await a.page.inputValue('#r-instrument'),'');
  assert.deepEqual(await researchOptions(a,'nyse:mu'),[same]);
  console.log('PASS same ticker ambiguity, private alias and leading zero retained in both views');
  stage='same tab account switch removes all private suggestions';
  await a.page.locator('#sidebar [data-do=account]').click();
  await a.page.locator('#member-logout').click();
  await a.page.locator('#member-auth').waitFor();
  assert(await a.page.evaluate(()=>!board&&!token));
  await b.loginHere(a);
  assert.deepEqual(await a.watches(),[]);
  await a.open(true);
  await absent(a,'独享苹果树');
  stage='second member still sees public Apple without prior aliases';
  includes(await a.search('苹果','NASDAQ:AAPL'),'NASDAQ:AAPL');
  assert.deepEqual(exact(await a.search('MU',MU),'MU'),[MU]);
  assert(!(await a.dialog.innerText()).includes('独享'));
  await a.cancel();
  await study(a);
  assert.deepEqual(await researchOptions(a,'独享苹果树'),[]);
  includes(await researchOptions(a,'苹果'),'NASDAQ:AAPL');
  assert.deepEqual(exact(await researchOptions(a,'MU'),'MU'),[MU]);
  assert(!(await a.page.locator('#main').innerText()).includes('港股前导零'));
  await researchOptions(a,'00700');
  assert(!(await a.page.locator('#r-instrument').innerText()).includes('港股前导零'));
  await assertNotTracked(a);
  assert.deepEqual([...a.errors,...b.errors],[]);
  console.log('PASS same-tab logout and fresh account cannot find another member aliases or instruments');
  stage='removed alias must disappear after refresh, public reference remains';
  await a.page.locator('#sidebar [data-do=account]').click();
  await a.page.locator('#member-logout').click();
  await a.loginHere(a);
  assert.equal((await a.watches()).length,3);
  await a.page.locator('.rail-watch [data-do=hub-entity][data-symbol="NASDAQ:AAPL"]').click();
  await a.idle();
  await a.page.locator('.r-title [data-do=unwatch]').click();
  await a.save();
  await a.reload();
  await a.open();
  await absent(a,'独享苹果树');
  includes(await a.search('苹果','NASDAQ:AAPL'),'NASDAQ:AAPL');
  await a.cancel();
  await study(a);
  assert.deepEqual(await researchOptions(a,'独享苹果树'),[]);
  includes(await researchOptions(a,'苹果'),'NASDAQ:AAPL');
  assert.deepEqual(a.writes,['NASDAQ:AAPL','NASDAQ:AAPL',same,same,'HKEX:00700','HKEX:00700','remove NASDAQ:AAPL']);
  assert.deepEqual(await a.interests(),before);
  await assertNotTracked(a);
  console.log('PASS removing private watch and refreshing clears alias, retains reference');
}

async function main(verifyCase) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'cagent-ticker-'));
  const env = { HOME: tmp, TMPDIR: tmp, LANG: 'en_US.UTF-8', PATH: '/usr/bin:/bin' };
  const service = spawn(path.join(process.cwd(), 'scripts', 'try_dual.command'),
    ['--no-browser','--root',path.join(tmp,'work')], { cwd: tmp, env, stdio: ['ignore','pipe','ignore'] });
  const exit = once(service,'exit');
  let browser, timer;
  try {
    let out = '';
    const url = await new Promise((resolve,reject) => {
      timer = setTimeout(() => reject(Error('Timeout')),25000);
      service.stdout.on('data',chunk => {
        out += chunk;
        const match = out.match(/http:\/\/127\.0\.0\.1:\d+\/workbench(?=\s)/);
        if (match) resolve(match[0]);
      });
      exit.then(() => reject(Error('Stopped')),reject);
    });
    clearTimeout(timer);
    const codes = Array.from(out.matchAll(/本机一次性邀请码 ([A-Za-z0-9_-]+)/g), m=>m[1]);
    assert.equal(codes.length,2);
    assert.notEqual(codes[0], codes[1]);
    browser = await chromium.launch({ channel: 'chrome', env, args: [
      '--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'
    ] });
    await verifyCase(browser,url,codes);
  } finally {
    clearTimeout(timer);
    if (browser) await browser.close();
    if (service.exitCode === null) service.kill('SIGINT');
    const kill = setTimeout(() => service.kill('SIGKILL'),5000);
    try { await exit; } finally { clearTimeout(kill); fs.rmSync(tmp,{recursive:true,force:true}); }
  }
}
const suites={pltr:[verifyPltr],legacy:[verify,verifyExtra],directory:[verifyDirectory],research:[verifyStudy],privacy:[verifyScopes]};
const selection=process.argv[2]||'all';
async function run(){
  const todo=selection==='all'?Object.values(suites).flat():suites[selection];
  assert(todo && todo.length,'Expected all, pltr, legacy, directory, research or privacy');
  for(const test of todo) await main(test);
}
run().catch(error => {
  // Never print form data, service output, auth secrets or session identifiers.
  console.error('FAIL',stage,error.name,String(error.stack).split('\n').filter(s=>s.includes(' at ')&&s.includes(path.basename(__filename))).join('\n'));
  process.exitCode=1;
});
