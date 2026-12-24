/** Goal 04A. Drive the isolated MU exercise through Chrome and two process restarts. */
'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const question = '产品结构还是交付成本拉低了本季毛利率？';
const locator = '演练业绩会 · 问答第 3 段';
const observation = '新平台通过初步验收，封装良率恢复仍需一个季度。';
const suggestion = '保留增量仓观察，下一季分别核对封装良率和可交付数量。';
const reason = '交付进度和良率恢复的节奏不同，需要分开验证。';
const words = '等下季客户验收，届时再核对交付进度。';

async function launch(tmp, test) {
  const service = spawn(path.join(__dirname, 'try_decision.command'),
    ['--no-browser', '--root', path.join(tmp, 'exercise')], {
      cwd: tmp, stdio: ['ignore', 'pipe', 'inherit'],
      env: {HOME: tmp, TMPDIR: tmp, PATH: '/usr/bin:/bin', LANG: 'en_US.UTF-8'}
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

async function visit(browser, url, saved, phase) {
  const context = await browser.newContext({
    viewport: {width: 1440, height: 960}, serviceWorkers: 'block', timezoneId: 'Asia/Shanghai'
  });
  const origin = new URL(url).origin, errors = [], writes = [];
  const actions = {
    deliver: ['/g4/decisions:exercise:gap', '/g4/decisions:exercise:hit'],
    revise: ['/g4/decisions:ask', '/desk/actions:resume', '/g4/decisions:supply',
      '/g4/decisions:confirm', '/g4/decisions:start', '/g4/decisions:confirm', '/g1/plan:create'],
    verify: []
  }[phase];
  await context.route('**/*', route => {
    const req = route.request(), target = new URL(req.url());
    if (target.origin !== origin) {
      errors.push('Blocked external request to ' + target.hostname);
      return route.abort();
    }
    if (req.method() !== 'GET') {
      const data = req.postDataJSON() || {};
      const op = [target.pathname.replace(/^\/api\/v2\/research/, ''), data.action, data.case]
        .filter(Boolean).join(':');
      if (req.method() !== 'POST' || (op !== '/demo/session' && !actions.includes(op))) {
        errors.push('Unexpected operation ' + op);
        return route.abort();
      }
      if (op !== '/demo/session') writes.push(op);
    }
    return route.continue();
  });
  await context.routeWebSocket('**/*', socket => {
    errors.push('Unexpected WebSocket');
    socket.close();
  });
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  page.on('pageerror', err => errors.push(err.message));
  context.on('page', () => errors.push('Unexpected new page'));
  const el = selector => page.locator(selector);
  const idle = () => page.waitForFunction(() => !document.body.hasAttribute('aria-busy'));
  const click = async selector => { await el(selector).click(); await idle(); };
  const nav = key => click('#sidebar [data-do=nav][data-key=' + key + ']');
  const field = key => el('#action-form [name=' + key + ']');
  const submit = async () => {
    await click('#action-form [type=submit]');
    if (await el('#dialog').isVisible()) throw Error(await el('#dialog .warning').innerText() || 'Form stayed open');
  };
  const actor = async key => {
    await click('#sidebar [data-do=account]');
    await click('#dialog [data-do=actor][data-key=' + key + ']');
    await nav('log');
  };
  const snapshot = () => page.evaluate(() => ({
    plans: board.g4.items, prices: board.g1.plan.plans.map(p => [p.plan_id, p.lot_id, p.threshold]),
    tasks: board.items.map(t => t.task_id).sort(), watchlist: board.watchlist,
    lots: board.g1.book.positions.map(p => [p.lot_id, p.instrument, p.lot, p.quantity, p.cost_price])
  }));
  const extra = async () => (await snapshot()).plans.find(p => p.id === saved.extra.id);
  const lot = p => '.p-lot[data-lot="' + p.lot_id + '"]';
  const checkOnlyExtra = async text => {
    assert.equal(await el('.p-urgent').count(), 1);
    assert.match(await el(lot(saved.extra) + '.p-urgent').innerText(), text);
    assert.match(await el(lot(saved.core)).innerText(), /客户验收/);
    assert.deepEqual((await snapshot()).plans.filter(p => p.id !== saved.extra.id), saved.unaffected);
  };
  const checkHistory = async () => {
    const plan = await extra();
    const events = plan.history.filter(h => h.kind === 'evidence').map(h => h.data);
    assert.deepEqual(events.map(e => [e.state, e.value]), [['quiet', '60'], ['gap', null], ['review', '57']]);
    assert(events.every(e => e.simulated));
    assert.equal(new Set(events.map(e => e.evidence_key)).size, 3);
  };
  const checkOwnerB = async () => {
    await actor('b');
    assert.deepEqual(await snapshot(), saved.b);
    assert.equal(await el('.p-urgent').count(), 0);
    assert(!await el('[data-case=hit]').isDisabled());
    const body = await el('body').textContent();
    for (const privateText of [question, observation, suggestion, reason, words]) {
      assert(!body.includes(privateText), 'Private decision text leaked to the other owner');
    }
  };
  const widths = async () => {
    for (const width of [390, 768, 1440]) {
      await page.setViewportSize({width, height: 960});
      const overflow = await page.evaluate(() =>
        [...document.querySelectorAll('html,#p-desk,.p-panel,.p-bridge,dialog[open]')]
          .filter(x => x.clientWidth && x.scrollWidth > x.clientWidth + 1)
          .map(x => [x.className || x.tagName, x.scrollWidth, x.clientWidth]));
      assert.deepEqual(overflow, [], 'Horizontal overflow at ' + width + ': ' + JSON.stringify(overflow));
    }
  };
  try {
    await page.goto(url);
    await el('#app').waitFor();
    await idle();
    assert(await page.evaluate(() => board.g4.exercise && board.g1.offline));
    assert(await el('#p-desk.p-home').isVisible(), 'MU exercise must open on the portfolio');
    await nav('log');
    if (phase === 'deliver') {
      saved.before = await snapshot();
      const plans = saved.before.plans.filter(p => p.instrument === 'NASDAQ:MU');
      assert.equal(plans.length, 2);
      saved.core = plans.find(p => p.lot === '底仓');
      saved.extra = plans.find(p => p.lot === '增量仓');
      assert.notEqual(saved.core.lot_id, saved.extra.lot_id);
      saved.unaffected = saved.before.plans.filter(p => p.id !== saved.extra.id);
      assert.equal(saved.core.active.terms.rule, null);
      assert.equal(saved.extra.active.terms.rule.threshold, '58');
      assert.equal(saved.extra.fact.value, '60');
      assert.equal(await el('.p-urgent').count(), 0);
      assert.match(await el('.p-currencies').innerText(), /USD/);
      assert.match(await el('.p-currencies').innerText(), /USDT/);
      await widths();
      await actor('b');
      saved.b = await snapshot();
      await actor('a');
      await click('[data-case=gap]');
      await checkOnlyExtra(/待核口径/);
      const gap = await extra();
      assert.equal(gap.fact.value, null);
      assert.match(gap.fact.quote, /GAAP/);
      assert(await el('[data-case=gap]').isDisabled());
      await click('[data-case=hit]');
      await checkOnlyExtra(/57%/);
      assert(await el('[data-case=hit]').isDisabled());
      await checkHistory();
      saved.hit = await snapshot();
      assert.deepEqual(saved.hit.lots, saved.before.lots);
    } else if (phase === 'revise') {
      assert.deepEqual(await snapshot(), saved.hit);
      await checkOnlyExtra(/57%/);
      assert(await el('[data-case=hit]').isDisabled());
      await nav('today');
      const link = '.m-note [data-p=open]';
      assert.equal(await el(link).count(), 1);
      assert.equal(await el(link).getAttribute('data-plan'), String(saved.extra.id));
      assert.match(await el('.m-notice').innerText(), /增量仓.*57%/);
      await click(link);
      assert.match(await el('.p-title').innerText(), /MU · 增量仓/);
      assert.match(await el('.p-what .p-value').innerText(), /60% → 57%.*58%/);
      assert.equal(await el('.p-thesis').innerText(), saved.extra.active.terms.thesis);
      await widths();
      await click('.p-what [data-p=ask]');
      await field('question').fill(question);
      await submit();
      assert.equal(await el('.p-bridge h3').innerText(), question);
      assert.equal(await el('.p-bridge [data-p=open]').getAttribute('data-plan'), String(saved.extra.id));
      const pending = await extra();
      assert.equal(pending.state, 'pending');
      assert.equal(pending.request.revision, 1);
      assert((await snapshot()).tasks.includes(pending.request.task_id));
      await widths();
      await click('.p-bridge [data-p=supply]');
      await field('locator').fill(locator);
      await field('observation').fill(observation);
      await field('proposed').fill(suggestion);
      await submit();
      const ready = await extra();
      assert.equal(ready.state, 'ready');
      assert.deepEqual(ready.active, saved.extra.active);
      assert.equal(ready.proposal.task_id, pending.request.task_id);
      assert.equal(await el('.p-thesis').innerText(), saved.extra.initial.words);
      assert.match(await el('#p-desk').innerText(), /当前 v1/);
      assert.equal(await el('.p-what .p-proposal blockquote').innerText(), observation);
      assert.match(await el('.p-title').innerText(), /MU · 增量仓/);
      await widths();
      await click('.p-what [data-p=confirm]');
      assert.equal(await field('thesis').inputValue(), suggestion);
      assert.equal((await extra()).revision, 1);
      await field('reason').fill(reason);
      await submit();
      const revised = await extra();
      assert.equal(revised.revision, 2);
      assert.equal(revised.active.reason, reason);
      assert.equal(revised.active.proposal.seq, ready.proposal.seq);
      assert.equal(await el('.p-thesis').innerText(), suggestion);
      assert.match(await el('#p-desk').innerText(), /当前 v2/);
      await click('.p-timeline > summary');
      const history = await el('.p-history').innerText();
      for (const text of ['本人确认 · v1', '本人确认 · v2', saved.extra.initial.words, suggestion, reason]) {
        assert(history.includes(text));
      }
      await nav('today');
      assert.equal(await el(link).count(), 0);
      await nav('log');
      await click('#view-heading [data-p=start]');
      await field('instrument').selectOption('NASDAQ:AMD');
      await field('intent').selectOption('watch');
      await field('words').fill(words);
      await submit();
      const draft = (await snapshot()).plans.at(-1);
      assert.equal(draft.initial.words, words);
      assert.equal(draft.active, null);
      assert.equal(draft.lot_id, null);
      await click('.p-what [data-p=confirm]');
      await submit();
      const recorded = await snapshot(), watch = recorded.plans.at(-1);
      assert.equal(watch.state, 'record');
      assert.equal(watch.active.terms.scenario.target, null);
      assert.equal(watch.active.terms.rule, null);
      assert.match(await el('#p-desk').innerText(), /仅作记录/);
      await click('[data-p=back]');
      await click(lot(saved.core) + ' [data-g1=plan]');
      assert.equal(await field('lot_id').inputValue(), String(saved.core.lot_id));
      assert.equal(await field('thesis').inputValue(), '');
      await field('threshold').fill('111.5');
      await submit();
      saved.final = await snapshot();
      assert.deepEqual(saved.final.plans, recorded.plans);
      assert.deepEqual(saved.final.lots, saved.before.lots);
      assert.deepEqual(saved.final.watchlist, saved.before.watchlist);
      assert.equal(saved.final.prices.length, 1);
      assert.deepEqual(saved.final.prices[0].slice(1), [saved.core.lot_id, '111.5']);
      assert.match(await el('#g-plans').innerText(), /111\.5/);
      await checkHistory();
      await checkOwnerB();
    } else {
      assert.deepEqual(await snapshot(), saved.final);
      assert.equal(await el('.p-urgent').count(), 0);
      await checkHistory();
      await nav('today');
      assert.equal(await el('.m-note [data-p=open]').count(), 0);
      await checkOwnerB();
    }
    assert.deepEqual(writes, actions);
    assert.deepEqual(errors, []);
    console.log('PASS 04A', phase);
  } catch (err) {
    console.error(phase, errors, writes, await el('dialog[open] .warning,.toast:visible').allInnerTexts());
    throw err;
  } finally {
    await context.close();
  }
}

async function main() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'cagent-g4-decisions-'));
  let browser;
  try {
    browser = await chromium.launch({channel: 'chrome', args: ['--disable-background-networking']});
    const saved = {};
    for (const phase of ['deliver', 'revise', 'verify']) {
      await launch(tmp, url => visit(browser, url, saved, phase));
    }
  } finally {
    if (browser) await browser.close();
    fs.rmSync(tmp, {recursive: true, force: true});
  }
}

main().catch(err => {
  console.error(String(err.stack || err).replace(/#demo=[\w-]+/g, '#demo=[redacted]'));
  process.exitCode = 1;
});
