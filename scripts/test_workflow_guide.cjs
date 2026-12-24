'use strict';

// Run with the same local Chrome and Playwright as test_workbench_ui.cjs.
const assert = require('node:assert/strict');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {chromium} = require('playwright');

async function run() {
  const browser = await chromium.launch({channel:'chrome', args:['--disable-background-networking']});
  try {
    const url = pathToFileURL(path.join(__dirname,'../docs/CAGENTOS_2_WORKFLOW_GUIDE.html')).href;
    const p = await browser.newPage({colorScheme:'light', serviceWorkers:'block'});
    const errors = [];
    p.setDefaultTimeout(3000);
    p.on('pageerror', e => errors.push(e.message));
    await p.route(/^https?:/, route => {
      errors.push(route.request().url());
      return route.abort();
    });
    const checkWidth = async label => assert(await p.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth
    ), 'Unexpected horizontal scroll on ' + label);
    const checkPhase = async hash => {
      await p.locator('[data-road="' + hash.slice(1) + '"]').waitFor({state:'visible'});
      assert.equal(await p.locator('[data-road]:visible').count(),1);
      assert.equal(await p.locator('.phase-rail a[aria-current]').getAttribute('href'),hash);
      assert.equal(await p.inputValue('#road-select'),hash);
      assert(await p.locator('#guide').isHidden());
    };

    await p.goto(url);
    assert.equal(await p.locator('#rows article').count(),52);
    const spots = new Set();
    for (const button of await p.locator('[data-hot]').all()) {
      await button.click();
      assert.equal(await button.getAttribute('aria-pressed'),'true');
      spots.add(await p.locator('#spot').getAttribute('style'));
    }
    assert.equal(spots.size,4);
    await p.click('#roadmap-nav');
    await checkPhase('#roadmap');
    await p.click('[data-paper-toggle]');
    await p.reload();
    await checkPhase('#roadmap');
    assert.equal(await p.locator('html').getAttribute('data-paper-theme'),'dark');
    await p.click('#road-next');
    await checkPhase('#roadmap-3');
    await p.click('.phase-rail a[href="#roadmap-4"]');
    await checkPhase('#roadmap-4');
    await p.goBack();
    await checkPhase('#roadmap-3');
    await p.goForward();
    await checkPhase('#roadmap-4');
    await p.click('#lookup');
    await p.locator('#query').fill('桑基图');
    assert.equal(await p.locator('#rows article:visible').count(),1);
    await p.click('#reset');
    assert.equal(await p.locator('#rows article:visible').count(),52);
    await p.selectOption('#group','看盘与筛选');
    assert(await p.locator('#rows article:visible').count()>0);
    assert.equal(await p.locator('#rows article:visible:not([data-section="看盘与筛选"])').count(),0);
    await p.click('[data-step="1"]');
    await p.waitForURL(url+'#stage');
    assert(await p.locator('#stage').isVisible());

    const links = await p.locator('.phase-rail a').evaluateAll(rows => rows.map(row=>row.hash));
    assert.equal(new Set(links).size,10);
    await p.goto(url+'#roadmap-3');
    await p.reload();
    await checkPhase('#roadmap-3');
    for (const width of [320,390,768,1024,1440]) {
      await p.setViewportSize({width,height:800});
      await p.click('[data-paper-toggle]');
      for (const hash of links) {
        if (await p.locator('#road-select').isVisible()) await p.selectOption('#road-select',hash);
        else await p.click('.phase-rail a[href="'+hash+'"]');
        await checkPhase(hash);
        await checkWidth(hash+' at '+width);
      }
      await p.click('.rehearse summary');
      await checkWidth('launcher at '+width);
      await p.click('.rehearse summary');
      await p.click('[data-step="0"]');
      await p.locator('#guide').waitFor({state:'visible'});
      await checkWidth('guide at '+width);
      await p.click('#roadmap-nav');
      await checkPhase('#roadmap');
    }
    await p.click('.road-title a');
    await p.waitForURL(/CAGENTOS_2_PHASE2B_ACCEPTANCE.html$/);
    assert.equal(await p.locator('main section').count(),6);
    const verify = async () => {
      assert.equal(await p.locator('main section:visible').count(),1);
      await p.waitForFunction(()=>document.querySelector('#example').naturalWidth>0);
      assert.equal(await p.locator('nav [aria-current]').count(),1);
    };
    for (const width of [1440,390,320]) {
      await p.setViewportSize({width,height:920});
      await p.click('[data-paper-toggle]');
      for (let i=0;i<6;i++) {
        await verify();
        await checkWidth('review '+width+' step '+i);
        await p.locator('main section:visible input').check();
        await p.click('#next');
      }
      assert.match(await p.locator('#progress').textContent(),/6 \/ 6/);
      await p.click('#reset');
      assert.match(await p.locator('#progress').textContent(),/0 \/ 6/);
    }
    await p.click('nav [href="#fills"]');
    assert(await p.locator('#fills').isVisible());
    await p.goBack();
    assert(await p.locator('#market').isVisible());
    await p.click('header a');
    await checkPhase('#roadmap');
    console.log('PASS: six lab review steps, screenshots, theme, mobile, checklist and guide links');
    assert.deepEqual(errors,[]);
    console.log('PASS: offline guide, 4 hotspots, 52 entries, 10 roadmap views, history, theme, 320–1440px');
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
