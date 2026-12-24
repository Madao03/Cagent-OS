/** Exercise the research extension with workbench components and synthetic data only. */
'use strict';
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');

const assets = path.resolve(__dirname, '../src/cagent_os/interfaces/http/static');
const read = name => readFileSync(path.join(assets, name), 'utf8');
const mu = 'NASDAQ:MU', nv = 'NASDAQ:NVDA';

async function run() {
  const browser = await chromium.launch({channel:'chrome',args:['--disable-background-networking']});
  try {
    const page = await browser.newPage({serviceWorkers:'block'});
    const errors = [];
    page.setDefaultTimeout(4000);
    page.on('pageerror', error=>errors.push(error.message));
    const url = 'https://offline.invalid/workbench';
    await page.route('**/*', route=>{
      if (route.request().url()===url) {
        return route.fulfill({
          contentType:'text/html',
          body:read('workbench/index.html').replace(/<script[^>]*><\/script>|<link[^>]*>/g,'')
        });
      }
      if (route.request().url()===url+'/assets/mark.svg') {
        return route.fulfill({contentType:'image/svg+xml',body:read('workbench/mark.svg')});
      }
      errors.push(route.request().url());
      return route.abort();
    });
    await page.goto(url);
    for (const css of ['paper/theme','workbench/app','workbench/chart','workbench/workspace','goal01/research']) {
      await page.addStyleTag({content:read(css+'.css')});
    }
    // Skip authentication boot. Keep the real tab controller and HTML helpers.
    await page.addScriptTag({content:read('workbench/app.js').replace('run(() => enter(actor));','')});
    await page.addScriptTag({content:read('workbench/workspace.js')});
    await page.addScriptTag({content:read('goal01/research.js')});
    await page.evaluate(({mu,nv})=>{
      $('#start').hidden=true;
      $('#app').hidden=false;
      labMode=true;
      window.marketChart={show(){},hide(){},resolve(){}};
      window.proofs=[];
      window.goalProof=id=>window.proofs.push(id);
      refresh=async()=>workspace.paint();
      const plan={
        instrument:mu,task_id:'mu-next',threshold:'125.000000000001',period:'1w',
        relation:'close_above',currency:'USD',lot:'原仓',state:'watching',price:100,
        distance_pct:25,next_question:'要查 <script> 吗？',reason:'等待收盘',
        expires_at:'2027-01-01T08:00:00+08:00'
      };
      const doc={
        id:7,edition:2,source:'SEC EDGAR',title:'MU 业绩 <b>原件</b>',symbol:mu,
        published_at:'2026-02-01T22:21:00Z'
      };
      board={
        watchlist:[mu,nv,'NYSE:MU'].map(instrument=>({instrument,label:instrument,group_name:'芯片'})),
        portfolio:{inbox:[]},items:[],
        day:{positions:[],brief:{documents:[
          doc, {...doc,id:8,source:'fixture',title:'模拟数据'},
          {...doc,id:9,symbol:nv,title:'英伟达原件'}
        ]}},
        g1:{quotes:{[mu]:{},[nv]:{}},plan:{plans:[plan,{...plan,instrument:'NYSE:MU',next_question:'另一交易所'}]}}
      };
    },{mu,nv});
    const open = symbol=>page.evaluate(symbol=>workspace.action('hub-entity',{symbol}),symbol);
    const sizes = async()=>{
      for (const width of [320,390,768,1400]) {
        await page.setViewportSize({width,height:860});
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),
          'horizontal overflow at '+width);
      }
    };
    await open(mu);
    assert.equal(await page.locator('[data-g1=plan]').count(),1);
    await page.evaluate(()=>g1Research.paint('company','NASDAQ:MU'));
    assert.equal(await page.locator('[data-g1=plan]').count(),1);
    assert.equal(await page.getAttribute('[data-g1=plan]','data-symbol'),mu);
    assert.equal(await page.getAttribute('.g1-plan [data-do=record]','data-id'),'mu-next');
    assert.equal(await page.getAttribute('.g1-case a:first-child','href'),'/goal01/research#company/MU');
    assert.match(await page.innerText('.g1-case'),/FY2025 Q2/);
    const detail = await page.innerText('#detail-body');
    assert.match(detail,/周线收盘价 > 125\.000000000001 USD/);
    assert.match(detail,/高 25%/);
    assert.match(detail,/2027-01-01 00:00 UTC/);
    assert.match(detail,/要查 <script> 吗？/);
    assert.match(detail,/MU 业绩 <b>原件<\/b>/);
    assert.doesNotMatch(detail,/模拟数据|另一交易所|英伟达原件|FY2025/);
    await page.evaluate(()=>{
      const show = window.goalProof;
      window.goalProof = id=>new Promise(resolve=>{
        window.finishProof=()=>{window.goalProof=show;resolve(show(id));};
      });
    });
    await page.click('[data-g1-proof]');
    assert.equal(await page.getAttribute('body','aria-busy'),'true');
    // A second operation cannot open a competing modal that the late
    // document would replace, dropping the user's unsaved work.
    await page.evaluate(()=>run(()=>modal('新建计划','',null,null)));
    assert.equal(await page.isVisible('#dialog'),false);
    await page.evaluate(()=>window.finishProof());
    await page.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
    assert.deepEqual(await page.evaluate(()=>window.proofs),[7]);
    await sizes();
    await page.evaluate(()=>document.documentElement.dataset.paperTheme='dark');
    await open(nv);
    assert.match(await page.innerText('.g1-case'),/FY2025 Q4/);
    assert.equal(await page.getAttribute('.g1-case a:first-child','href'),'/goal01/research#company/NVDA');
    assert.equal(await page.locator('.g1-plan').count(),0);
    assert.doesNotMatch(await page.innerText('#detail-body'),/MU 业绩|要查/);
    await page.click('[data-g1-proof]');
    assert.deepEqual(await page.evaluate(()=>window.proofs),[7,9]);
    await open('NYSE:MU');
    assert.equal(await page.locator('#detail-head .g1-case, [data-g1-proof], [data-g1=plan]').count(),0);
    await page.evaluate(()=>workspace.action('hub-industry',{key:'芯片'}));
    assert.equal(await page.locator('a[href="/goal01/research#industry/NVDA/all"]').count(),1);
    assert.equal(await page.locator('[data-g1=plan],[data-g1-proof]').count(),0);
    await sizes();
    await page.evaluate(()=>{independent=true;g1Research.paint('industry','','芯片');});
    assert.equal(await page.locator('[data-g1-research]').count(),0);
    assert.deepEqual(errors,[]);
    console.log('PASS: scoped research, dated archives, proof links, private plans, responsive layout');
  } finally {
    await browser.close();
  }
}

run().catch(error=>{console.error(error);process.exitCode=1;});
