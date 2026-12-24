/** Goal 04B. Use only the disposable exercise process started by this test. */
'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const api = '/api/v2/research';
const reason = '甲的复盘，等待价偏低，七天内没有成交。';
const follow = '下次先查回踩幅度的分布。';
const orderNote = '甲单独补录的后加仓模拟委托';
const localEnv = tmp => ({HOME: tmp, TMPDIR: tmp, PATH: '/usr/bin:/bin', LANG: 'en_US.UTF-8'});
// Chromium drops a trailing zero seconds component from datetime-local values.
const dateInput = iso => iso.slice(0, 19).replace(/:00$/, '');

async function launch(tmp, test) {
  const service = spawn(path.join(__dirname, 'try_execution.command'),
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

async function visit(browser, url, mobile) {
  const context = await browser.newContext({
    viewport: mobile ? {width: 390, height: 844} : {width: 1440, height: 960},
    isMobile: mobile, hasTouch: mobile, serviceWorkers: 'block', timezoneId: 'Asia/Shanghai'
  });
  const origin = new URL(url).origin, errors = [], writes = [], statuses = [];
  const expected = mobile ? [] : ['manual', 'csv', 'csv', 'json', 'reviews'];
  let reviewedBasis;
  await context.route('**/*', route => {
    const request = route.request(), target = new URL(request.url());
    const block = msg => { errors.push(msg); return route.abort(); };
    if (target.origin !== origin) return block('Unexpected origin ' + target.hostname);
    if (request.method() === 'GET') return route.continue();
    const op = target.pathname;
    if (request.method() !== 'POST' || ![api + '/demo/session', api + '/g4b/replay',
      api + '/g4b/reports', api + '/g4b/reviews'].includes(op)) return block('Unexpected request ' + op);
    if (op.endsWith('/reports') || op.endsWith('/reviews')) {
      const body = request.postDataJSON();
      const kind = op.endsWith('/reports') ? body.format : 'reviews';
      if (writes.length >= expected.length || kind !== expected[writes.length] ||
        !body.request_id || body.plan !== (kind === 'reviews' ? 3 : 1)
        || body.revision !== 1 || body.account !== 'paper' || body.venue !== 'OKX') {
        return block('Unexpected write or scope ' + op);
      }
      if (kind === 'reviews' && (!reviewedBasis || body.expected_basis !== reviewedBasis)) {
        return block('Review did not identify the displayed execution basis');
      }
      writes.push(kind);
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
  // Inspect the exact responses used to render the page. No test-side API writes.
  let replay;
  page.on('response', response => {
    const op = new URL(response.url()).pathname;
    if (op === api + '/g4b/replay') replay = response;
    if (op === api + '/g4b/reports' || op === api + '/g4b/reviews') statuses.push(response.status());
  });
  const el = selector => page.locator(selector);
  const idle = () => page.waitForFunction(() => !document.body.hasAttribute('aria-busy'));
  const click = async selector => { await el(selector).click(); await idle(); };
  const action = name => click('[data-ex="' + name + '"]:visible');
  const field = name => el('#action-form [name="' + name + '"]');
  const submit = async (invalid = false) => {
    await click('#action-form [type=submit]');
    if (invalid) {
      assert(await el('#dialog').isVisible());
      assert.match(await el('#dialog .warning').innerText(), /\S/);
    } else if (await el('#dialog').isVisible()) {
      throw Error(await el('#dialog .warning').innerText() || 'Form stayed open');
    }
  };
  const widths = async () => {
    const overflow = await page.evaluate(() =>
      [...document.querySelectorAll('html,#p-desk,#b-journal,.b-tabs,.b-layout,#b-journal .p-panel,dialog[open]')]
        .filter(node => node.clientWidth && node.scrollWidth > node.clientWidth + 1)
        .map(node => [node.id || node.tagName, node.clientWidth, node.scrollWidth]));
    assert.deepEqual(overflow, [], 'Horizontal overflow: ' + JSON.stringify(overflow));
  };
  const journal = async (plan, mode = 'live') => {
    await el('#b-journal[data-plan="' + plan + '"][data-mode="' + mode + '"]').waitFor();
    await idle();
    await widths();
    assert(replay?.ok(), 'Expected a successful replay');
    const view = await replay.json();
    assert.equal(view.plan, plan);
    assert.equal(view.revision, 1);
    return view;
  };
  const select = async plan => {
    await click('[data-ex=select][data-plan="' + plan + '"]:visible');
    return journal(plan);
  };
  const snapshot = () => page.evaluate(() => board.g1.book.positions.map(p => [p.lot, p.lot_id, p.quantity]));
  const file = async (name, text) => {
    await el('#g4b-file').setInputFiles({
      name, mimeType: name.endsWith('.csv') ? 'text/csv' : 'application/json', buffer: Buffer.from(text)
    });
    await page.waitForFunction(() => !document.querySelector('#g4b-file').disabled);
    assert.equal(await field('content').inputValue(), text);
    assert.equal(await field('format').inputValue(), name.split('.').pop());
  };

  async function resolvePending(initial) {
    const time = kind => Date.parse(initial.events.find(e => e.kind === kind).at);
    const sale = time('self_report') - 120000;
    const order = new Date(sale - 60000);
    await action('manual');
    await field('kind').selectOption('order');
    await field('event_id').fill('O5');
    await field('side').selectOption('sell');
    await field('qty').fill('4');
    // The form is local time in this browser. Confirm the original UTC instant survives.
    const local = dateInput(new Date(+order + 8 * 3600000).toISOString());
    await field('at').fill(local);
    await field('note').fill(orderNote);
    await widths();
    await submit();
    const placed = await journal(1);
    assert.equal(Date.parse(placed.events.find(e => e.event_id === 'O5').at), +order - order.getUTCMilliseconds());
    assert(placed.execution.pending && !placed.execution.fills.length);
    const at = new Date(sale).toISOString();
    const checked = new Date(time('timeout') + 60000).toISOString();
    const first = 'fill,F5,' + at + ',O5,4,117,0';
    const lines = ['kind,event_id,at,order_id,qty,price,fee', first, first,
      'balance,B5,' + checked + ',,6,,'];
    await action('file');
    await file('bad.csv', [...lines, 'balance,invalid,' + checked + ',,1e-5,,'].join('\n'));
    await submit(true);
    await file('reports.csv', lines.join('\n'));
    await submit();
    const resolved = await journal(1);
    assert.equal(resolved.duplicates, 1);
    assert.equal(resolved.execution.position, '6');
    assert(resolved.execution.reconciled && !resolved.execution.pending);
    assert.match(await el('#b-timeline').textContent(), /F5/);

    await action('file');
    await file('repeat.json', JSON.stringify([
      {kind: 'fill', event_id: 'F5', at, order_id: 'O5', qty: '4.00', price: '117', fee: '0'}
    ]));
    await submit();
    const repeated = await journal(1);
    assert.equal(repeated.duplicates, 2);
    assert.deepEqual(repeated.execution, resolved.execution);
  }

  try {
    await page.goto(url);
    await el('#app').waitFor();
    const partial = await journal(2);
    assert(await page.evaluate(() => board.g4b.exercise && board.g1.offline));
    const before = await snapshot();
    assert.equal(before.find(p => p[0] === '底仓')[2], '20');
    assert.equal(partial.duplicates, 1);
    assert.deepEqual(partial.execution.fills.map(e => e.event_id), ['F1']);
    assert.equal(partial.execution.sold, '4');
    assert.equal(partial.execution.position, '6');
    assert.equal(partial.execution.orders[0].cancelled, '6');
    assert.equal(await el('#b-timeline li b').filter({hasText: '成交 · F1'}).count(), 1);
    assert.match(await el('#b-timeline .b-duplicate').innerText(), /重复 F1.*去重/);
    assert.match(await el('#b-journal').innerText(), /增量仓/);
    await action('manage');
    await field('account').fill('other-paper');
    await submit();
    const empty = await journal(2);
    assert.equal(empty.account, 'other-paper');
    assert.equal(empty.events.length, 0);
    assert(!(await el('#b-timeline').textContent()).includes('F1'));

    const claim = await select(1);
    if (!mobile) {
      assert(claim.execution.pending && !claim.execution.fills.length);
      assert.match(await el('#b-timeline').innerText(), /超时/);
      await resolvePending(claim);
    } else {
      assert.equal(claim.duplicates, 2);
      assert(claim.execution.reconciled && claim.execution.position === '6');
      assert.match(await el('#b-timeline').textContent(), /F5/);
      for (const button of ['manual', 'file']) {
        await action(button);
        await widths();
        await click('#action-form [data-do=close]');
      }
    }
    const wait = await select(3);
    assert.equal(wait.execution.state, 'expired');
    assert.equal(wait.outcome.category, 'unfilled');
    assert.equal(wait.outcome.cash_result, '0');
    assert.equal(wait.outcome.actual_pct, null);
    assert.equal(wait.outcome.benchmark_start, null);
    const outcome = await el('#b-outcome').innerText();
    for (const value of ['102', '119', '现金']) assert(outcome.includes(value));
    if (!mobile) {
      reviewedBasis = wait.basis_id;
      await action('review');
      await field('research').selectOption('supported');
      await field('planning').selectOption('adjust');
      await field('execution').selectOption('none');
      await field('reason').fill(reason);
      await field('follow_up').fill(follow);
      await submit();
    }
    const reviewed = await journal(3);
    assert.equal(reviewed.reviews.length, 1);
    assert.equal(reviewed.reviews[0].reason, reason);
    const review = await el('#b-reviews').innerText();
    for (const value of [reason, follow, '得到支持', '需要调整', '没有执行']) assert(review.includes(value));

    await select(4);
    await action('cutoff');
    const earlier = await journal(4, 'cutoff');
    assert.equal(earlier.execution.difference, '-4');
    assert.equal(earlier.outcome.actual_pct, null);
    assert(!(await el('#b-timeline').textContent()).includes('F8'));
    assert.equal(await el('#b-journal [data-ex=manual],#b-journal [data-ex=review],#b-journal [data-ex=file]').count(), 0);
    await action('later');
    const corrected = await journal(4, 'later');
    assert.equal(earlier.at, corrected.at);
    assert(corrected.execution.reconciled && corrected.outcome.actual_pct != null);
    assert.match(await el('#b-timeline').textContent(), /F8/);
    await action('custom');
    await field('at').fill(dateInput(earlier.at));
    await field('known_at').fill(dateInput(earlier.known_at));
    await submit();
    const custom = await journal(4, 'custom');
    assert.deepEqual(custom.execution, earlier.execution);
    await action('live');
    await journal(4);
    assert.deepEqual(await snapshot(), before);

    await action('back');
    await el('#p-desk.p-home').waitFor();
    await action('entry');
    await el('#b-journal').waitFor();
    const current = await el('#b-journal').getAttribute('data-plan');
    await click('#b-journal [data-p=open][data-plan="' + current + '"]');
    await el('#p-desk.p-detail').waitFor();
    assert.equal(await el('.p-thesis').innerText(), partial.terms.thesis);
    await action('entry');
    await journal(Number(current));

    if (!mobile) {
      await click('#sidebar [data-do=account]');
      await click('#dialog [data-do=actor][data-key=b]');
      await journal(2);
      const other = await select(1);
      assert(other.execution.pending && !other.execution.fills.length);
      assert(!JSON.stringify(other).includes(orderNote));
      assert.equal((await select(3)).reviews.length, 0);
      for (const privateText of [reason, follow, orderNote]) {
        assert(!(await el('body').textContent()).includes(privateText), 'Private text survived owner switch');
      }
    }
    assert.deepEqual(writes, expected);
    assert.deepEqual(statuses, mobile ? [] : [200, 422, 200, 200, 200]);
    assert.deepEqual(errors, []);
    console.log('PASS 04B', mobile ? 'phone after restart' : 'desktop, imports and owner isolation');
  } catch (error) {
    console.error({mobile, errors, writes, statuses}, await el('dialog[open] .warning,.toast:visible').allInnerTexts());
    throw error;
  } finally {
    await context.close();
  }
}

async function newObservation(browser, url) {
  const context = await browser.newContext({
    viewport: {width: 1440, height: 960}, serviceWorkers: 'block', timezoneId: 'Asia/Shanghai'
  });
  const origin = new URL(url).origin, errors = [], writes = [];
  const expected = ['start', 'confirm', 'order', 'reject'];
  const btc = 'OKX:BTC-USDT', words = '独立观察 BTC 回踩，等待七天，保留现金。';
  const day = n => new Date(Date.now() + n * 86400000).toISOString().slice(0, 10);
  const horizon = day(28), benchmark = 'OKX:ETH-USDT';
  const terms = {side: 'buy', qty: '3', price: '101.5', expires_on: day(7), capital: '500', benchmark_cost: '0.5'};
  let plan, replay;
  await context.route('**/*', route => {
    const request = route.request(), target = new URL(request.url());
    const block = msg => { errors.push(msg); return route.abort(); };
    if (target.origin !== origin) return block('Unexpected origin ' + target.hostname);
    if (request.method() === 'GET') return route.continue();
    const op = target.pathname;
    if (request.method() !== 'POST') return block('Unexpected request ' + op);
    if (op === api + '/demo/session' || op === api + '/g4b/replay') return route.continue();
    const body = request.postDataJSON();
    let action;
    if (op === api + '/g4/decisions') {
      action = body.action;
      const initial = action === 'start' && body.instrument === btc && body.lot_id === null &&
        body.intent === 'watch' && !body.quick && body.expected_version === 0;
      const confirmation = action === 'confirm' && plan && body.plan === plan &&
        body.choice === 'watch' && body.expected_version === 1;
      if (!initial && !confirmation) return block('Unexpected decision target');
    } else if (op === api + '/g4b/reports') {
      if (!plan || body.plan !== plan || body.revision !== 1 || body.format !== 'manual' ||
        body.account !== 'paper' || body.venue !== 'OKX') return block('Unexpected report target');
      action = JSON.parse(body.content).kind;
      if (!['order', 'reject'].includes(action)) return block('Unexpected report type');
    } else return block('Unexpected write ' + op);
    if (!body.request_id || action !== expected[writes.length]) return block('Unexpected action ' + action);
    writes.push(action);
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
  page.on('response', response => {
    const path = new URL(response.url()).pathname;
    if (path === api + '/g4b/replay') replay = response;
    if (response.request().method() === 'POST' && !response.ok()) errors.push(path + ' ' + response.status());
  });
  const el = selector => page.locator(selector);
  const field = name => el('#action-form [name="' + name + '"]');
  const idle = () => page.waitForFunction(() => !document.body.hasAttribute('aria-busy'));
  const click = async selector => { await el(selector).click(); await idle(); };
  const submit = async () => {
    await click('#action-form [type=submit]');
    if (await el('#dialog').isVisible()) throw Error(await el('#dialog .warning').innerText() || 'Form stayed open');
  };
  const snapshot = () => page.evaluate(() => ({
    version: board.g1.book.version,
    lots: board.g1.book.positions.map(p => [p.lot_id, p.instrument, p.lot, p.quantity, p.currency, p.as_of])
  }));
  const journal = async () => {
    await el('#b-journal[data-plan="' + plan + '"][data-mode=live]').waitFor();
    const view = await replay.json();
    assert.equal(view.plan, plan);
    assert.equal(view.revision, 1);
    assert.equal(view.lot_id, null);
    assert.deepEqual(view.terms.execution, terms);
    assert.deepEqual(await snapshot(), before);
    return view;
  };
  // Forms have one-second resolution. Wait for a representable moment strictly after the prior event.
  const after = stamp => page.waitForFunction(ms => Math.floor(Date.now() / 1000) * 1000 > ms, Date.parse(stamp));
  let before;
  try {
    await page.goto(url);
    await el('#b-journal[data-plan="2"]').waitFor();
    await idle();
    assert(await page.evaluate(() => board.g4b.exercise && board.g1.offline));
    before = await snapshot();
    await click('[data-ex=back]');
    await click('#view-heading [data-p=start]');
    await field('instrument').selectOption(btc);
    await field('lot').selectOption('');
    await field('words').fill(words);
    await field('intent').selectOption('watch');
    await click('#action-form > details > summary');
    await field('horizon').fill(horizon);
    await click('#action-form summary:has-text("基准、资金与不动方案")');
    await field('benchmark').fill(benchmark);
    await field('unchanged').fill('保留模拟现金，未成交不增加数量。');
    await click('#action-form summary:has-text("事前执行计划")');
    await field('ex_side').selectOption(terms.side);
    for (const key of ['qty', 'price', 'expires_on', 'capital', 'benchmark_cost']) {
      await field('ex_' + key).fill(terms[key]);
    }
    await submit();
    const draft = await page.evaluate(text => board.g4.items.find(p => p.initial.words === text), words);
    assert(draft && draft.id > 4 && !draft.active && draft.lot_id === null);
    assert.deepEqual(draft.initial.terms.execution, terms);
    plan = draft.id;
    assert.equal(await el('#p-desk [data-ex=entry]').count(), 0);
    await click('.p-what [data-p=confirm]');
    for (const [key, value] of Object.entries(terms)) assert.equal(await field('ex_' + key).inputValue(), value);
    await submit();
    await click('[data-ex=entry][data-plan="' + plan + '"]');
    const confirmed = await journal();
    assert.equal(confirmed.instrument, btc);
    assert.equal(confirmed.choice, 'watch');
    assert.equal(confirmed.horizon, horizon);
    assert.equal(confirmed.terms.benchmark, benchmark);
    assert.equal(confirmed.events.length, 0);
    assert.equal(confirmed.execution.position, '0');

    await after(confirmed.confirmed_at);
    await click('[data-ex=manual]');
    await field('kind').selectOption('order');
    await field('event_id').fill('OB-BUY');
    await field('side').selectOption(terms.side);
    await field('qty').fill(terms.qty);
    await field('price').fill(terms.price);
    // Midnight UTC is 08:00 in this isolated browser.
    await field('expires_at').fill(dateInput(terms.expires_on + 'T08:00:00'));
    await submit();
    const placed = await journal();
    assert.equal(placed.execution.state, 'open');
    assert.equal(placed.execution.orders[0].remaining, '3');
    assert.equal(Date.parse(placed.events[0].expires_at), Date.parse(terms.expires_on + 'T00:00:00Z'));
    await after(placed.events[0].at);
    await click('[data-ex=manual]');
    await field('kind').selectOption('reject');
    await field('event_id').fill('OB-REJECT');
    await field('order_id').fill('OB-BUY');
    await field('note').fill('演练场所拒绝该委托。');
    await submit();
    const result = await journal();
    assert.deepEqual(result.events.map(x => x.kind), ['order', 'reject']);
    assert.equal(result.execution.state, 'rejected');
    assert.equal(result.execution.orders[0].remaining, '0');
    assert.equal(result.execution.orders[0].unfilled, '3');
    assert.equal(result.execution.position, '0');
    assert.deepEqual(result.execution.fills, []);
    assert.equal(result.outcome.category, 'unfilled');
    assert.match(await el('#b-timeline').innerText(), /拒绝.*OB-REJECT/);
    assert.match(await el('#b-execution').innerText(), /已拒绝/);
    await click('#b-journal [data-p=open][data-plan="' + plan + '"]');
    assert.equal(await el('.p-thesis').innerText(), words);
    assert.deepEqual(await snapshot(), before);
    assert.deepEqual(writes, expected);
    assert.deepEqual(errors, []);
    console.log('PASS 04A to 04B new BTC observation, rejected simulated order, unchanged portfolio');
  } catch (error) {
    console.error({errors, writes}, await el('dialog[open] .warning,.toast:visible').allInnerTexts());
    throw error;
  } finally {
    await context.close();
  }
}

async function main() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'cagent-g4b-ui-'));
  let browser;
  try {
    browser = await chromium.launch({
      channel: 'chrome', env: localEnv(tmp),
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']
    });
    for (const mobile of [false, true]) await launch(tmp, url => visit(browser, url, mobile));
    const fresh = fs.mkdtempSync(path.join(tmp, 'observation-'));
    await launch(fresh, url => newObservation(browser, url));
  } finally {
    if (browser) await browser.close();
    fs.rmSync(tmp, {recursive: true, force: true});
  }
}

main().catch(error => {
  console.error(String(error.stack || error).replace(/#demo=[\w-]+/g, '#demo=[redacted]'));
  process.exitCode = 1;
});
