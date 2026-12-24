/** Historical industry graph, standalone under the desk's self-only CSP. */
'use strict';
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');

async function run() {
  const browser = await chromium.launch({channel:'chrome',args:['--disable-background-networking']});
  try {
    const page = await browser.newPage({serviceWorkers:'block'});
    const origin = 'https://offline.invalid';
    const files = ['paper/theme.css','workbench/app.css','workbench/workspace.css','goal01/industry.css'];
    const script = 'goal01/industry.js';
    const errors = [];
    page.setDefaultTimeout(4500);
    page.on('pageerror',error=>errors.push(error.message));
    page.on('console',msg=>{if (msg.type()==='error') errors.push(msg.text());});
    await page.route('**/*',route=>{
      const url = route.request().url();
      if (url===origin+'/') return route.fulfill({
        contentType:'text/html',
        headers:{'Content-Security-Policy':"default-src 'self'; object-src 'none'; frame-src 'none'"},
        body:'<!doctype html><html lang="zh-CN"><meta charset="utf-8">'+
          files.map(name=>'<link rel="stylesheet" href="/'+name+'">').join('')+
          '<main id="workspace"><div id="graph"></div></main><script src="/'+script+'"></script></html>'
      });
      const name = [...files,script].find(name=>url===origin+'/'+name);
      if (name) return route.fulfill({
        contentType:name===script?'application/javascript':'text/css',
        body:readFileSync(path.resolve(__dirname,'../src/cagent_os/interfaces/http/static',name),'utf8')
      });
      errors.push(url);
      return route.abort();
    });
    await page.goto(origin);
    await page.evaluate(()=>{
      window.calls=[];
      window.paintGraph=symbol=>g3Industry.paint(document.querySelector('#graph'),{
        symbol,
        openCompany:instrument=>calls.push(['company',instrument]),
        openEvent:id=>calls.push(['event',id]),
        createTopic:(instrument,question)=>calls.push(['topic',instrument,question])
      });
      paintGraph('NASDAQ:MU');
    });
    const node = key=>page.locator('[data-industry-node="'+key+'"]');
    const scope = key=>page.locator('[data-industry-scope="'+key+'"]');
    const select = key=>scope(key).click();
    const event = id=>page.locator('[data-event-id="'+id+'"]');
    const edges = page.locator('svg>path[data-evidence]');
    const ids = selector=>page.locator(selector+' [data-event-id]').evaluateAll(
      buttons=>buttons.map(b=>b.dataset.eventId)
    );
    const nv='nvda-fy25-q4-v1', mu='mu-fy25-q2-v1', fab='nvda-fy25-fab-v1',
      mem='nvda-fy25-mem-v1',channel='nvda-fy25-channel-v1';
    const records=await page.evaluate(()=>g3Industry.events);
    assert.deepEqual(records.map(r=>r.id).sort(),[nv,mu,fab,mem,channel].sort());
    for (const item of records) {
      assert(item.fact && item.impact.length && item.related.includes(item.issuer));
      assert(item.end<item.date && item.sources.length);
      assert(item.sources.every(s=>s.label && s.url.startsWith('https://')));
    }
    assert.equal(await node('MU').getAttribute('aria-pressed'),'true');
    assert.equal(await page.locator('[data-industry-node]:visible').count(),8);
    assert.equal(await edges.count(),7);
    assert.deepEqual(await ids('.gi-detail'),[mem]);
    assert.deepEqual(await ids('.gi-news'),[nv,mu]);
    await event(mem).click();
    await event(mu).click();
    await page.click('[data-industry-company=MU]');
    await page.click('[data-industry-topic]');
    const calls=await page.evaluate(()=>window.calls);
    assert.deepEqual(calls.slice(0,3),[['event',mem],['event',mu],['company','NASDAQ:MU']]);
    assert.equal(calls[3][1],'NASDAQ:MU');
    assert.match(calls[3][2],/美光.*HBM/);

    await node('Samsung').click();
    const samsung=page.locator('path[data-from=Samsung]');
    assert.equal(await samsung.getAttribute('data-evidence'),fab+' '+mem);
    assert.deepEqual(await ids('.gi-detail'),[fab,mem]);
    await select('fab');
    assert.equal(await node('Samsung').getAttribute('aria-pressed'),'true');
    assert.equal(await samsung.getAttribute('data-evidence'),fab);
    assert.equal(await edges.count(),2);
    assert.deepEqual(await ids('.gi-detail'),[fab]);
    assert.deepEqual(await ids('.gi-news'),[]);
    assert(!await node('MU').isVisible());
    assert.doesNotMatch(await page.innerText('.gi-detail'),/存储器|美光/);
    await node('TSM').press('Enter');
    assert.match(await page.innerText('.gi-detail h3'),/台积电/);
    assert.match(await page.innerText('.gi-news'),/未收录/);
    await select('mem');
    assert.equal(await node('NVDA').getAttribute('aria-pressed'),'true');
    assert.equal(await edges.count(),3);
    assert.deepEqual(await ids('.gi-news'),[mu]);
    await node('Samsung').click();
    assert.equal(await samsung.getAttribute('data-evidence'),mem);
    assert.deepEqual(await ids('.gi-detail'),[mem]);
    assert.doesNotMatch(await page.innerText('.gi-detail'),/代工/);
    await page.evaluate(()=>paintGraph());
    assert.equal(await node('Samsung').getAttribute('aria-pressed'),'true');
    assert.equal(await scope('mem').getAttribute('aria-pressed'),'true');
    await select('channel');
    await node('CSP').click();
    assert.deepEqual(await ids('.gi-detail'),[channel]);
    assert.match(await page.innerText('.gi-detail'),/间接客户/);
    assert.equal(await page.locator('path[stroke-dasharray][data-to=CSP]').count(),1);
    assert.equal(await page.locator('path[data-from=NVDA]').count(),3);
    await page.click('[data-industry-company=NVDA]');
    assert.deepEqual(await page.evaluate(()=>calls.at(-1)),['company','NASDAQ:NVDA']);
    assert.match(await page.innerText('.gi-capex'),/超过 50 美元[\s\S]+未知/);
    assert.match(await page.getAttribute('.gi-capex a','href'),/^https:\/\/www\.microsoft\.com\//);
    await page.click('[data-industry-reset]');
    assert.deepEqual(await ids('.gi-detail'),[fab,mem,channel]);
    for (const width of [1400,768,390,320]) {
      await page.setViewportSize({width,height:890});
      await page.evaluate(width=>document.documentElement.dataset.paperTheme=width===390?'dark':'light',width);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'overflow at '+width);
      // Each arrow must still join the two intended buttons after reflow.
      await page.waitForFunction(()=>[...document.querySelectorAll('path[data-from]')].every(path=>{
        const box=key=>document.querySelector('[data-industry-node="'+key+'"]').getBoundingClientRect();
        const a=box(path.dataset.from), b=box(path.dataset.to);
        const rect=path.ownerSVGElement.getBoundingClientRect();
        const start=path.getPointAtLength(0),end=path.getPointAtLength(path.getTotalLength());
        return start.x<end.x && Math.abs(rect.left+start.x-a.right)<1 &&
          Math.abs(rect.left+end.x-b.left+2)<1 && rect.top+start.y>a.top && rect.top+start.y<a.bottom &&
          rect.top+end.y>b.top && rect.top+end.y<b.bottom;
      }));
      const endpoints=await page.locator('path[data-to=NVDA]').evaluateAll(paths=>
        paths.map(p=>p.getPointAtLength(p.getTotalLength()).y)
      );
      assert.equal(new Set(endpoints).size,4);
    }
    await select('mem');
    await node('MU').click();
    await page.evaluate(()=>{g3Industry.clear();paintGraph();});
    assert.equal(await node('NVDA').getAttribute('aria-pressed'),'true');
    assert.equal(await scope('all').getAttribute('aria-pressed'),'true');
    await page.evaluate(()=>paintGraph('NYSE:MU'));
    assert.equal(await node('MU').getAttribute('aria-pressed'),'false');
    assert.match(await page.innerText('#graph'),/该标的未收录/);
    assert.equal(await page.locator('iframe, [style], [data-g1=plan], a[href^="/"]').count(),0);
    assert.equal(page.context().pages().length,1);
    assert.deepEqual(errors,[]);
    console.log('PASS: inline industry graph, relationship evidence, dated events, scope, handoffs, owner reset and responsive paths');
  } finally {
    await browser.close();
  }
}

run().catch(error=>{console.error(error);process.exitCode=1;});
