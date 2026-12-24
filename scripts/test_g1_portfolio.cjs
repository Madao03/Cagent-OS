/** Run with Playwright on NODE_PATH. The launcher and Chrome use isolated test data. */
'use strict';
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const launcher = path.join(__dirname, 'open_cagent.command');
const label = '仅甲可见的模拟批次';
const upload = 'instrument,label,lot,quantity,currency,cost_price\nHKEX:00700,模拟港股,文件仓,35,HKD,280';
const portfolio = '/api/v2/research/g1/portfolio';

async function launch(tmp, exercise) {
  const server = spawn(launcher, ['--offline', '--no-browser', '--root', path.join(tmp, 'desk')], {
    cwd:tmp,
    env:{HOME:tmp, TMPDIR:tmp, PATH:'/usr/bin:/bin', LANG:'en_US.UTF-8', PYTHON_DOTENV_DISABLED:'1'},
    stdio:['ignore', 'pipe', 'inherit'],
  });
  const exit = once(server, 'exit');
  let timer;
  try {
    const url = await new Promise((resolve, reject) => {
      timer = setTimeout(() => reject(Error('Offline server did not start')), 15000);
      let text = '';
      server.stdout.on('data', chunk => {
        text += chunk;
        const match = text.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+(?=\s)/);
        if (match && text.includes('离线缓存')) resolve(match[0]);
      });
      exit.then(() => reject(Error('Offline server exited early')), reject);
    });
    clearTimeout(timer);
    await exercise(url);
  } finally {
    clearTimeout(timer);
    server.kill('SIGINT');
    const timeout = setTimeout(() => server.kill('SIGKILL'), 5000);
    try { await exit; } finally { clearTimeout(timeout); }
  }
}

async function scenario(browser, url, restarted) {
  const ctx = await browser.newContext({
    viewport:{width:1380, height:960}, timezoneId:'UTC', serviceWorkers:'block',
  });
  const origin = new URL(url).origin;
  const errors = [], writes = [];
  await ctx.route('**/*', route => {
    const request = route.request(), target = new URL(request.url());
    if (target.origin !== origin) {
      errors.push('Unexpected external request to ' + target.hostname);
      return route.abort();
    }
    if (request.method() !== 'GET' && !target.pathname.endsWith('/demo/session')) {
      if (request.method() !== 'POST' || target.pathname !== portfolio) {
        errors.push('Unexpected mutation on ' + target.pathname);
        return route.abort();
      }
      writes.push(request.postDataJSON().format);
    }
    return route.continue();
  });
  const page = await ctx.newPage();
  page.setDefaultTimeout(6500);
  page.on('pageerror', error => errors.push(error.message));
  const idle = () => page.waitForFunction(() => !document.body.hasAttribute('aria-busy'));
  const click = async locator => {
    await locator.click();
    await idle();
  };
  const form = page.locator('#action-form');
  const field = key => form.locator('[name="' + key + '"]');
  const rows = page.locator('#g1 .g-item:has([data-g1=position])');
  const row = (symbol, lot) => rows.filter({hasText:symbol})
    .filter({has:page.locator('h3', {hasText:lot})});
  const check = async (symbol, lot, quantity) => {
    const item = row(symbol, lot);
    assert.equal(await item.count(), 1, symbol + ' ' + lot);
    const text = (await item.locator('small').first().innerText()).split('·').map(s => s.trim());
    assert.deepEqual(text.slice(0, 2), [symbol, quantity + ' 单位']);
  };
  async function log() {
    await click(page.locator('#sidebar [data-do=nav][data-key=log]'));
    await page.locator('#g1 [data-g1=import]').waitFor();
    assert.match(await page.innerText('#g1 .g-bar'), /离线缓存/);
  }
  async function save(expected = 200) {
    const [response] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === portfolio && r.request().method() === 'POST'),
      click(form.locator('[type=submit]')),
    ]);
    assert.equal(response.status(), expected);
    if (expected === 200) {
      await page.locator('#dialog').waitFor({state:'hidden'});
    } else {
      assert(await page.locator('#dialog[open]').isVisible());
      assert((await form.locator('.warning').innerText()).trim());
    }
  }
  async function importPositions(format, file = false) {
    await click(page.locator('#g1 [data-g1=import]'));
    await field('format').selectOption(format);
    if (file) {
      // An invalid second line must not commit the first, or consume the
      // dialog's request ID before the corrected file can be submitted.
      await field('content').fill(upload + '\nNASDAQ:AMD,无效行,错误仓,-1,USD,1');
      await save(422);
      assert.equal(await rows.count(), 10);
      await form.locator('#g-file').setInputFiles({
        name:'synthetic.csv', mimeType:'text/csv', buffer:Buffer.from(upload),
      });
      await page.waitForFunction(() => document.querySelector('#action-form textarea').value.includes('文件仓'));
      assert.equal(await field('content').inputValue(), upload);
    } else {
      await click(form.locator('#g-sample'));
      assert((await field('content').inputValue()).length > 0);
    }
    await save();
  }
  try {
    await page.goto(url);
    await page.locator('#g1 .g-tape .g-bar').waitFor();
    await idle();
    await log();
    if (!restarted) {
      assert.equal(await rows.count(), 4);
      await check('NASDAQ:MU', '观察仓', '10');
      for (const format of ['csv','json','okx','usmart']) await importPositions(format);
      await importPositions('csv', true);
      await click(row('NASDAQ:MU', '观察仓').locator('[data-g1=position]'));
      assert.equal(await field('quantity').inputValue(), '10');
      assert.equal(await field('cost_price').inputValue(), '210');
      for (const key of ['instrument','lot','currency']) assert(!await field(key).isEditable());
      await field('label').fill(label);
      await field('quantity').fill('17.125');
      await field('cost_price').fill('196.75');
      await save();
    }
    assert.equal(await rows.count(), 11);
    await check('NASDAQ:AMD', '试验仓', '3');
    await check('NASDAQ:NVDA', '试验仓', '2');
    await check('NASDAQ:NVDA', '底仓', '16');
    await check('OKX:BTC-USDT', 'OKX', '0.02');
    await check('OKX:BTC-USDT', '现货', '0.025');
    await check('CASH:USDT', 'OKX', '1500');
    await check('CASH:USD', 'uSMART', '200');
    await check('CASH:USD', '现金', '5800');
    await check('HKEX:00700', '文件仓', '35');
    await check('NASDAQ:MU', 'uSMART', '12');
    await check('NASDAQ:MU', label, '17.125');
    const edited = row('NASDAQ:MU', label);
    assert.match(await edited.innerText(), /196\.75/);
    assert.equal(await edited.locator('[data-g1=position]').getAttribute('data-id'), '1');

    await click(page.locator('#sidebar [data-do=account]'));
    await click(page.locator('[data-do=actor][data-key=b]'));
    const privateData = /仅甲可见的模拟批次|17\.125|试验仓|文件仓|uSMART/;
    assert.doesNotMatch(await page.locator('body').textContent(), privateData);
    await log();
    assert.equal(await rows.count(), 4);
    await check('NASDAQ:MU', '观察仓', '5');
    await check('CASH:USD', '现金', '2400');
    assert.doesNotMatch(await page.locator('body').textContent(), privateData);
    assert.deepEqual(writes, restarted ? [] : ['csv','json','okx','usmart','csv','csv','manual']);
    assert.deepEqual(errors, []);
    console.log(restarted
      ? 'PASS restart retained quantities, cost and private actor scope with no further writes'
      : 'PASS four simulated import formats, file picker, separate lots, manual edit and actor switch');
  } catch (error) {
    if (errors.length) console.error('Browser errors:', errors);
    throw error;
  } finally {
    await ctx.close();
  }
}

(async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'cagent-g1-portfolio-'));
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome', args:['--disable-background-networking']});
    for (const restarted of [false, true]) {
      await launch(tmp, url => scenario(browser, url, restarted));
    }
  } finally {
    if (browser) await browser.close();
    fs.rmSync(tmp, {recursive:true, force:true});
  }
})().catch(error => {
  console.error(String(error.stack || error).replace(/#demo=[\w-]+/g, '#demo=[redacted]'));
  process.exitCode = 1;
});
