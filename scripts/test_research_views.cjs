/** Offline regression for the standalone research review, never a real widget or user profile. */
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {chromium} = require('playwright');

const url = pathToFileURL(path.resolve(__dirname, '../docs/CAGENTOS_2_RESEARCH_VIEWS.html')).href;
const widget = 'https://www.tradingview-widget.com/embed-widget/advanced-chart/?locale=zh_CN';

async function run() {
  const browser = await chromium.launch({channel:'chrome',args:['--disable-background-networking']});
  try {
    const p = await browser.newPage({
      viewport:{width:1250,height:880},colorScheme:'light',serviceWorkers:'block'
    });
    const frames = [], errors = [];
    p.setDefaultTimeout(4500);
    p.on('pageerror',error=>errors.push(error.message));
    await p.route('**/*',route=>{
      const req = route.request();
      if (req.url().startsWith('file:')) return route.continue();
      if (req.url().split('#')[0] === widget && req.method() === 'GET' &&
          req.isNavigationRequest() && req.frame() !== p.mainFrame()) {
        frames.push(req.headers());
        return route.fulfill({contentType:'text/html',body:'<!doctype html><title>Offline fixture</title>'});
      }
      errors.push(new URL(req.url()).origin);
      return route.abort();
    });
    const go = async hash => {
      await p.goto(url + hash);
      await p.waitForURL(url + hash);
    };
    const event = async (container, id) => {
      await p.locator(container+' [data-event-id="'+id+'"]').click();
      await p.locator('#eventPanel').waitFor({state:'visible'});
      assert.equal(new URL(p.url()).hash.split('/')[1],id);
      assert((await p.innerText('#eventDate')).includes(id));
    };
    const company = async ticker=>{
      await p.waitForFunction(k=>document.getElementById('coTitle').textContent.includes('NASDAQ:'+k),ticker);
      assert(await p.isVisible('#companyBody'));
      assert.equal(await p.locator('#market-chart iframe').count(),1);
      const src = await p.locator('#market-chart iframe').getAttribute('src');
      assert.equal(JSON.parse(decodeURIComponent(new URL(src).hash.slice(1))).symbol,'NASDAQ:'+ticker);
    };
    const fits = async width=>{
      await p.setViewportSize({width,height:850});
      assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'overflow at '+width);
    };
    await go('#company/MU');
    await company('MU');
    await p.fill('#eps','4');
    await p.fill('#pe','20');
    assert.match(await p.innerText('#valuation'),/80\.00/);
    await event('#companyEvents','nvda-fy25-q4-v1');
    assert.equal(new URL(p.url()).hash,'#event/nvda-fy25-q4-v1/company/MU');
    await p.click('[data-jump=NVDA]');
    await company('NVDA');
    assert.equal(await p.inputValue('#eps'),'');
    await p.goBack();
    await company('MU');
    assert.equal(await p.inputValue('#eps'),'4');
    assert.equal(await p.inputValue('#pe'),'20');
    assert(!await p.isVisible('#eventPanel'));

    await p.click('#locate');
    await p.waitForSelector('#node-MU[aria-pressed=true]');
    assert.equal(await p.locator('iframe').count(),0);
    await p.selectOption('#scope','fab');
    await p.click('#node-TSM');
    await p.waitForURL(url+'#industry/TSM/fab');
    await p.waitForSelector('#node-TSM[aria-pressed=true]');
    assert(!await p.isVisible('#node-MU'));
    assert.equal(await p.locator('#sectorEvents [data-event-id]').count(),0);
    assert.match(await p.innerText('#sectorEvents'),/未收录/);
    assert(!/美光|MU/.test(await p.innerText('#sectorEvents')));
    assert.equal(await p.locator('#nodeInfo [data-event-id]').count(),1);
    await event('#nodeInfo','nvda-fy25-fab-v1');
    assert.match(await p.innerText('#eventContent'),/晶圆/);
    assert(!/美光|MU/.test(await p.innerText('#eventContent')));
    await p.reload();
    await p.waitForSelector('#eventPanel[open]');
    assert.equal(await p.inputValue('#scope'),'fab');
    assert.match(await p.innerText('#nodeInfo h2'),/台积电/);
    await p.keyboard.press('Escape');
    await p.waitForURL(url+'#industry/TSM/fab');
    await p.waitForSelector('#eventPanel',{state:'hidden'});
    await p.selectOption('#scope','mem');
    await p.click('#node-MU');
    await p.waitForURL(url+'#industry/MU/mem');
    await p.waitForSelector('#node-MU[aria-pressed=true]');
    assert.equal(await p.locator('#sectorEvents [data-event-id]').count(),1);
    await event('#sectorEvents','mu-fy25-q2-v1');
    const title = await p.innerText('#eventTitle');
    await p.click('#closeEvent');
    await p.waitForURL(url+'#industry/MU/mem');
    await event('#nodeInfo','nvda-fy25-mem-v1');
    assert.match(await p.innerText('#eventContent'),/存储器/);
    await p.click('[data-jump=MU]');
    await company('MU');
    await event('#companyEvents','mu-fy25-q2-v1');
    assert.equal(await p.innerText('#eventTitle'),title);
    await p.click('#closeEvent');
    await p.waitForURL(url+'#company/MU');
    await go('#event/mu-fy25-q2-v1');
    await p.waitForSelector('#eventPanel[open]');
    assert.equal(await p.innerText('#eventTitle'),title);
    await p.click('#closeEvent');
    await p.waitForURL(url+'#company/MU');
    await company('MU');
    await p.waitForLoadState('networkidle');
    const before = frames.length;
    for (const hash of ['#company/ANT','#company/HKEX:100','#company/constructor',
                        '#industry/Unknown/all','#event/future-version',
                        '#event/mu-fy25-q2-v1/industry/TSM/fab']) {
      await go(hash);
      await p.waitForSelector('#unknown:visible');
      assert(!await p.isVisible('#companyBody'));
      assert(!await p.isVisible('#eventPanel'));
      assert.equal(await p.locator('iframe').count(),0);
      assert(!/英伟达/.test(await p.innerText('#coTitle')));
    }
    assert.equal(frames.length,before);
    await go('#company/NVDA');
    await company('NVDA');
    assert.match(await p.locator('#income .ci-wide').getAttribute('aria-label'),/22,091/);
    await go('#company/MU');
    await company('MU');
    assert.match(await p.locator('#income .ci-wide').getAttribute('aria-label'),/1,583/);

    // Inject into the in-memory drawing only, leaving the review and historic amounts intact.
    const draw = await p.evaluate(()=>drawIncome.toString());
    const loss = draw.replace('opex:1190, op:1773, other:-15, pre:1758, tax:177, equity:2, net:1583',
      'opex:3190, op:-227, other:-15, pre:-242, tax:-20, equity:2, net:-220');
    assert.notEqual(loss,draw);
    await p.addScriptTag({content:'window.drawLoss = '+loss});
    await p.evaluate(()=>window.drawLoss(document.querySelector('#income'),'MU'));
    assert.equal(await p.locator('#income rect,#income .ci-track').count(),0);
    assert.match(await p.innerText('#income .signed-amounts'),/所得税收益\s*\+20/);
    assert.match(await p.innerText('#income .signed-amounts'),/净利润\s*-220/);
    for (const w of [1250,768,390,320]) {
      await fits(w);
      await p.click('[data-paper-toggle]');
    }
    assert(frames.length>0 && frames.every(h=>!h.authorization&&!h.cookie&&!h.referer));
    assert.deepEqual(errors,[]);
    console.log('PASS research review: scoped relation evidence, event links, history, missing symbols and signed losses');
  } finally {
    await browser.close();
  }
}

run().catch(error=>{console.error(error); process.exitCode=1;});
