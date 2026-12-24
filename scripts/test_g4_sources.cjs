/** Goal 04A decision sources on a disposable, ordinary offline desk. */
'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const mu = 'NASDAQ:MU';
const extra = '甲的补充仓';
const initial = '甲的回踩初判，等交付确认。';
const quote = '甲的客户验收推迟，仍需核对 <em>交付单</em>。';
const thesis = '甲的判断，订单尚未通过验收。';
const revision = '甲的后续判断，只适用于观察仓。';
const reason = '验收结果没有披露，继续等待。';
const question = '甲的独立课题，二期订单能否续约？';
const rejection = '甲的否决理由，缺少续约证据。';
const api = '/api/v2/research';

async function launch(tmp, exercise) {
  const service = spawn(path.join(__dirname, 'open_cagent.command'),
    ['--offline', '--no-browser', '--root', path.join(tmp, 'desk')], {
      cwd: tmp, stdio: ['ignore', 'pipe', 'inherit'],
      env: {HOME: tmp, TMPDIR: tmp, PATH: '/usr/bin:/bin', LANG: 'en_US.UTF-8'}
    });
  const exit = once(service, 'exit');
  let timer;
  try {
    const url = await new Promise((resolve, reject) => {
      timer = setTimeout(() => reject(Error('Offline desk did not start')), 25000);
      let output = '';
      service.stdout.on('data', chunk => {
        output += chunk;
        const match = output.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+(?=\s)/);
        if (match && output.includes('离线缓存')) resolve(match[0]);
      });
      exit.then(() => reject(Error('Offline desk stopped early')), reject);
    });
    clearTimeout(timer);
    await exercise(url);
  } finally {
    clearTimeout(timer);
    service.kill('SIGINT');
    const kill = setTimeout(() => service.kill('SIGKILL'), 5000);
    try { await exit; } finally { clearTimeout(kill); }
  }
}

async function check(browser, url, saved, restarted) {
  const context = await browser.newContext({
    serviceWorkers: 'block', viewport: {width: 1440, height: 960}, timezoneId: 'UTC'
  });
  const origin = new URL(url).origin, errors = [], writes = [];
  const permitted = new Set(['/demo/session', ...(restarted ? [] : [
    '/g1/portfolio:json', '/portfolio:capture', '/commands:create', '/desk/actions:resume',
    '/g2/act:initial', '/g2/run', '/g3/memory:save', '/g4/decisions:start', '/g4/decisions:confirm'
  ])]);
  await context.route('**/*', route => {
    const request = route.request(), target = new URL(request.url());
    if (target.origin !== origin) {
      errors.push('Blocked external request to ' + target.hostname);
      return route.abort();
    }
    if (request.method() !== 'GET') {
      const name = target.pathname.slice(api.length);
      const data = request.postDataJSON() || {};
      const action = data.action || data.format;
      const key = name + (action ? ':' + action : '');
      if (request.method() !== 'POST' || !target.pathname.startsWith(api) || !permitted.has(key)) {
        errors.push('Unexpected operation ' + key);
        return route.abort();
      }
      writes.push(key);
    }
    return route.continue();
  });
  await context.routeWebSocket('**/*', socket => {
    errors.push('Unexpected WebSocket');
    socket.close();
  });
  const page = await context.newPage();
  page.on('pageerror', err => errors.push(err.message));
  context.on('page', () => errors.push('Unexpected new page'));
  page.setDefaultTimeout(8000);
  const el = selector => page.locator(selector);
  const idle = () => page.waitForFunction(() => !document.body.hasAttribute('aria-busy'));
  const click = async selector => { await el(selector).click(); await idle(); };
  const nav = name => click('#sidebar [data-do=nav][data-key=' + name + ']');
  const field = name => el('#action-form [name=' + name + ']');
  const widths = async () => {
    const original = page.viewportSize();
    for (const width of [390, 768, 1440]) {
      await page.setViewportSize({width, height: 900});
      const overflow = await page.evaluate(() =>
        [...document.querySelectorAll('html,#p-desk,.p-panel,.p-source,dialog[open]')]
          .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
          .map(el => [el.className || el.tagName, el.scrollWidth, el.clientWidth]));
      assert.deepEqual(overflow, [], 'Horizontal overflow at ' + width + ': ' + JSON.stringify(overflow));
    }
    await page.setViewportSize(original);
  };
  const submit = async () => {
    await click('#action-form [type=submit]');
    assert(!await el('#dialog').isVisible(), await el('#dialog .warning').textContent());
  };
  const actor = async key => {
    await click('#sidebar [data-do=account]');
    await click('#dialog [data-do=actor][data-key=' + key + ']');
  };
  const selectCompany = async () => {
    await nav('tasks');
    await page.selectOption('#r-instrument', mu);
    await idle();
    assert.equal(await page.inputValue('#r-instrument'), mu);
  };
  const plans = () => page.evaluate(() => board.g4.items);
  const latest = () => page.evaluate(() => board.g4.items.at(-1));
  const snapshot = () => page.evaluate(() => ({
    holdings: board.g1.book.positions, watchlist: board.watchlist, pricePlans: board.g1.plan
  }));
  const signal = async () => {
    await nav('watch');
    await click('#g2-strategy [data-g2=signal][data-symbol="' + mu + '"]');
  };
  const locked = async () => {
    assert.match(await page.innerText('#g2-strategy .i-body'), /先记录.*初判/);
    assert.equal(await el('#g2-strategy .i-evidence').count(), 0);
    const review = await page.evaluate(s => board.g2.strategy.reviews[s], mu);
    assert.deepEqual(review, {locked: true, checks: []});
  };
  // Use the current authenticated session to check stale or misrouted writes
  // that the form prevents selecting. Any accepted write fails the test.
  const rejected = async (source, lot, status) => {
    const result = await page.evaluate(async ([instrument, origin, lot_id]) => {
      try {
        await req('/g4/decisions', {
          action: 'start', request_id: uid(), expected_version: 0,
          instrument, origin, lot_id, book_version: board.g1.book.version,
          words: '拒绝错配', terms: {thesis: '拒绝错配'}, intent: 'wait'
        });
        return 200;
      } catch (err) { return err.status; }
    }, [mu, source, lot]);
    assert.equal(result, status);
  };

  try {
    await page.goto(url);
    await el('#app').waitFor();
    await idle();
    assert(await page.evaluate(() => board.g1.offline && !board.g4.exercise));
    if (!restarted) {
      // Seed a second lot via the existing manual import, before any decision.
      await nav('log');
      await click('#p-desk [data-g1=import]');
      await field('format').selectOption('json');
      await field('content').fill(JSON.stringify([{
        instrument: mu, label: '美光', lot: extra, quantity: '2', currency: 'USD', cost_price: '122'
      }]));
      await submit();
      saved.before = await snapshot();
      const lots = saved.before.holdings.filter(p => p.instrument === mu);
      assert.equal(lots.length, 2);
      saved.extra = lots.find(p => p.lot === extra).lot_id;
      const old = lots.find(p => p.lot !== extra).lot_id;

      await signal();
      await locked();
      await click('#g2-strategy [data-action=initial]');
      await field('note').fill(initial);
      await submit();
      await click('#g2-strategy .i-body .i-fold > summary');
      assert.equal(await el('#g2-strategy .i-evidence:visible').count(), 3);
      const run = await page.evaluate(() => board.g2.strategy);
      await click('#g2-strategy [data-p=fromSignal]');
      assert.equal(await field('words').inputValue(), initial);
      assert.equal(await field('lot').count(), 0);
      await field('intent').selectOption('skip');
      await submit();
      const skipped = await latest();
      assert.equal(skipped.active.choice, 'skip');
      assert.equal(skipped.active.reason, initial);
      assert.equal(skipped.lot_id, null);
      const source = skipped.initial.origin;
      assert(source.synthetic && source.kind === 'strategy');
      assert.equal(source.version, run.edition);
      assert.equal(source.strategy.rule, run.version);
      assert.deepEqual(source.strategy.daily.pending, run.latest.pending);
      assert.deepEqual(source.review.checks, run.reviews[mu].checks);
      assert.equal(source.review.at, run.at);
      assert.equal(source.review.cutoff, run.latest.close_time);
      await click('#p-desk .p-fold > summary:has-text("二次审查")');
      assert((await page.innerText('#p-desk')).includes(source.references[0].quote));
      await widths();
      assert.deepEqual(await snapshot(), saved.before);

      // Keep the locked candidate but change the replay window and edition.
      await signal();
      await click('#g2-strategy [data-g2=config]');
      await field('sessions').fill('22');
      await submit();
      await signal();
      await locked();
      assert.equal(await page.evaluate(() => board.g2.strategy.edition), run.edition + 1);
      await rejected({kind: 'strategy', version: run.edition}, null, 409);
      await click('#g2-strategy [data-p=fromSignal]');
      assert.equal(await field('words').inputValue(), '');
      await field('words').fill('甲的新版候选，只跟踪研究。');
      await field('intent').selectOption('study');
      await submit();
      const study = await latest();
      assert.equal(study.state, 'study');
      assert.deepEqual((await plans())[0], skipped);
      await signal();
      assert.equal(await el('#g2-strategy [data-action=initial]').count(), 0);
      await click('#g2-strategy [data-p=open][data-plan="' + study.id + '"]');
      assert((await page.innerText('.p-dl')).includes(study.initial.words));

      await selectCompany();
      await click('#view-heading [data-do=hub-capture]');
      await field('title').fill('甲的验收底稿');
      await field('locator').fill('模拟合同第 4 条');
      await field('text').fill('模拟演练。' + quote);
      await submit();
      await click('#r-memory [data-study=judge]');
      await field('task_id').selectOption('');
      await field('hypothesis').fill(thesis);
      await field('disproof').fill('客户取消订单');
      await field('next_step').fill('核对签收记录');
      await field('source').selectOption({index: 1});
      await field('quote').fill(quote);
      await submit();
      await click('#r-memory [data-p=fromMemory]');
      assert.equal(await field('words').inputValue(), thesis);
      await field('lot').selectOption(String(saved.extra));
      await field('intent').selectOption('hold');
      await widths();
      await submit();
      const draft = await latest();
      saved.plan = draft.id;
      assert.equal(draft.active, null);
      assert.equal(draft.lot_id, saved.extra);
      assert.equal(draft.initial.origin.kind, 'memory');
      assert.equal(draft.initial.origin.references[0].quote, quote);
      await click('.p-source summary');
      assert.equal(await page.innerText('.p-source blockquote'), quote);
      assert.equal(await el('.p-source em').count(), 0);
      await click('#p-desk [data-p=confirm]');
      await field('choice').selectOption('wait');
      await field('reason').fill(reason);
      await submit();
      const confirmed = await latest();
      assert.equal(confirmed.active.reason, reason);
      assert.equal(confirmed.active.choice, 'wait');
      assert.equal(confirmed.initial.choice, 'hold');

      // A later judgment on the same report can be pinned to the other lot.
      // Neither its lot nor its wording should transfer to the saved decision.
      await selectCompany();
      await click('#r-memory [data-study=judge]');
      await field('task_id').selectOption('brief-mu-demand');
      await field('hypothesis').fill(revision);
      await submit();
      await click('#r-memory [data-p=fromMemory]');
      assert.equal(await field('lot').count(), 0);
      assert((await page.innerText('#dialog')).includes('批次 #' + old));
      await click('#dialog .icon-btn[data-do=close]');
      const version = draft.initial.origin.version;
      await rejected({kind: 'memory', version}, saved.extra, 409);
      await rejected({kind: 'memory', version: version + 1}, saved.extra, 409);
      assert.deepEqual(await latest(), confirmed);

      await selectCompany();
      await click('#view-heading [data-do=manual]');
      await field('instrument').fill(mu);
      await field('question').fill(question);
      await field('lot').fill('独立研究');
      await field('note').fill(rejection);
      await submit();
      await click('[data-p=fromTask]');
      assert.equal(await field('words').inputValue(), rejection);
      await field('intent').selectOption('reject');
      await submit();
      const decision = await latest();
      assert.equal(decision.active.choice, 'reject');
      assert.equal(decision.active.reason, rejection);
      assert.equal(decision.initial.origin.title, question);
      assert.equal(decision.initial.origin.kind, 'task');
      assert.equal(decision.initial.origin.notebook_version, 0);
      assert.deepEqual(decision.initial.origin.references, []);
      saved.decisions = await plans();
      assert.equal(saved.decisions.length, 4);
      assert.deepEqual(await snapshot(), saved.before);
      assert.equal(writes.filter(k => k === '/g1/portfolio:json').length, 1);

      await actor('b');
      await signal();
      await locked();
      const {task_id} = decision.initial.origin;
      await rejected({kind: 'task', task_id, version: 1}, null, 404);
      await nav('log');
      assert.deepEqual(await plans(), []);
      assert.doesNotMatch(await page.textContent('body'), /甲的|拒绝错配/);
      assert.equal(await page.evaluate(() => board.g3.memory.items.length), 0);
      await actor('a');
    }
    await nav('log');
    assert.deepEqual(await plans(), saved.decisions);
    assert.deepEqual(await snapshot(), saved.before);
    await widths();
    await click('.p-lot[data-lot="' + saved.extra + '"] [data-p=open][data-plan="' + saved.plan + '"]');
    assert((await page.innerText('.p-title')).includes(extra));
    assert((await page.innerText('.p-source')).includes(thesis));
    assert(!(await page.textContent('#p-desk')).includes(revision));
    assert((await page.innerText('.p-dl')).includes(reason));
    await click('.p-source summary');
    assert.equal(await page.innerText('.p-source blockquote'), quote);
    if (restarted) assert.deepEqual(writes, ['/demo/session']);
    assert.deepEqual(errors, []);
    console.log(restarted ? 'PASS 04A restart preserved sources, citations and lot IDs'
      : 'PASS 04A locked reviews, decisions from strategy, research and task, and owner isolation');
  } catch (err) {
    console.error(errors, await el('dialog[open] .warning,.toast:visible').allInnerTexts());
    throw err;
  } finally {
    await context.close();
  }
}

async function main() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'cagent-g4-sources-'));
  let browser;
  try {
    browser = await chromium.launch({channel: 'chrome', args: ['--disable-background-networking']});
    const saved = {};
    for (const restarted of [false, true]) {
      await launch(tmp, url => check(browser, url, saved, restarted));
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
