/** First-use entry and recovery hints, with a throwaway local invitation only. */
'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {randomInt} = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

async function main() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(),'cagent-entry-'));
  const env = {HOME:tmp,TMPDIR:tmp,PATH:'/usr/bin:/bin',LANG:'en_US.UTF-8'};
  const server = spawn(path.resolve(__dirname,'try_dual.command'),
    ['--no-browser','--root',path.join(tmp,'work')], {cwd:tmp,env,stdio:['ignore','pipe','ignore']});
  const exit = once(server,'exit');
  let browser,timer;
  try {
    let output = '';
    const url = await new Promise((ok,no)=>{
      timer = setTimeout(()=>no(Error('Startup timed out')),25000);
      server.stdout.on('data',data=>{
        output += data;
        const match = output.match(/http:\/\/127\.0\.0\.1:\d+\/workbench(?=\s)/);
        if (match) ok(match[0]);
      });
      exit.then(()=>no(Error('Unexpected stop')),no);
    });
    clearTimeout(timer);
    const codes=Array.from(output.matchAll(/本机一次性邀请码 ([A-Za-z0-9_-]+)/g),m=>m[1]);
    assert.equal(codes.length,2);
    browser=await chromium.launch({channel:'chrome',env,
      args:['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
    const page=await browser.newPage({serviceWorkers:'block',colorScheme:'light'});
    page.setDefaultTimeout(8000);
    const errors=[], writes=[];
    page.on('pageerror',()=>errors.push('page error'));
    await page.route('**/*',route=>{
      const request=route.request(),target=new URL(request.url());
      if (target.origin===new URL(url).origin) {
        if (request.method()==='GET') return route.continue();
        if (request.method()==='POST'&&target.pathname==='/api/v1/auth/register') {
          writes.push('register');
          return route.continue();
        }
      }
      errors.push('unexpected request');
      return route.abort();
    });
    const el=x=>page.locator(x);
    const idle=()=>page.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
    const pick=async name=>{
      await el('[data-member-mode="'+name+'"]').click();
      await idle();
      assert.equal(await el('[data-member-mode="'+name+'"]').getAttribute('aria-pressed'),'true');
    };
    await page.goto(url+'#strategy/validation');
    await el('#member-auth').waitFor();await idle();
    assert.equal(await el('[data-member-mode]').count(),2);
    for (const width of [1440,768,390,320]) {
      await page.setViewportSize({width,height:width<500?840:960});
      await el('[data-paper-toggle]').click();
      let selectorY;
      for (const mode of ['register','login']){
        await pick(mode);
        const bounds=await el('[data-member-mode]').evaluateAll(buttons=>buttons.map(b=>b.getBoundingClientRect()));
        assert.equal(bounds[0].top,bounds[1].top);
        assert(bounds[0].right<=bounds[1].left && bounds[1].bottom<630);
        if(selectorY!==undefined)assert(Math.abs(selectorY-bounds[0].top)<2,'Entry controls moved');
        selectorY=bounds[0].top;
        const text=await el('#start').innerText();
        for(const s of ['首次使用','凭邀请注册','已有内测账号','主站','启动','7 天'])assert(text.includes(s));
        assert(codes.every(c=>!text.includes(c)));
        assert(await page.evaluate(()=>[document.documentElement,...document.querySelectorAll('#start,.mb-panel,#member-auth,[data-member-mode]')]
          .every(n=>n.scrollWidth<=n.clientWidth+1)));
        assert.equal(await el('[name=invitation_code]').count(),mode==='register'?1:0);
      }
    }
    await el('#start details summary').click();
    for (const s of ['忘记 PIN','过期','已用','补发'])assert((await el('#start details').innerText()).includes(s));
    await pick('register');
    const pin=String(randomInt(100000,1000000));
    async function submit(code){
      for(const [key,value] of Object.entries({username:'member.test',pin,repeat:pin,invitation_code:code}))
        await el('#member-auth [name='+key+']').fill(value);
      await el('#member-auth [type=submit]').click();await idle();
    }
    // A timeout may happen after the account was created. Avoid prompting
    // someone to request a new code before trying the account they chose.
    await page.route(new URL(url).origin+'/api/v1/auth/register',
      route=>route.fulfill({status:503,json:{detail:'unavailable'}}),{times:1});
    await submit('unavailable');
    const interrupted=await el('#mb-error').innerText();
    assert(interrupted.includes('未收到注册结果')&&interrupted.includes('登录'));
    for(const name of ['pin','repeat','invitation_code'])assert(!await el('[name='+name+']').inputValue());
    await submit('not-issued-for-test');
    const rejection=await el('#mb-error').innerText();
    for(const term of ['登录','补发'])assert(rejection.includes(term));
    assert(!rejection.includes('not-issued-for-test')&&!rejection.includes(pin));
    await submit(codes[0]);
    await el('#c-validation').waitFor();
    assert.equal(page.url(),url);
    assert.deepEqual(writes,['register','register']);
    assert.deepEqual(errors,[]);
    console.log('PASS first-use entry, invitation guidance, recovery, registration to strategy, 320–1440px');
  } finally {
    clearTimeout(timer);
    if(browser)await browser.close();
    if(server.exitCode===null)server.kill('SIGINT');
    const kill=setTimeout(()=>server.kill('SIGKILL'),5000);
    try{await exit;}finally{clearTimeout(kill);fs.rmSync(tmp,{recursive:true,force:true});}
  }
}
main().catch(err=>{
  // Do not include form inputs, invitation codes or tokens in a failing test.
  console.error(err.name,String(err.stack).split('\n').filter(s=>s.includes('    at ')&&s.includes('test_merge_login.cjs')).join('\n'));
  process.exitCode=1;
});
