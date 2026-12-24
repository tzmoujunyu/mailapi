const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM, VirtualConsole} = require('jsdom');
const root = path.resolve(__dirname, '../../mailapi_shared/static');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

async function page(t, {handler, passkeyHandler, available=true, conditional=false, initial={step:'username'}, origin='http://localhost:8001'}={}) {
  const virtualConsole = new VirtualConsole(), errors=[];
  virtualConsole.on('jsdomError', error => { if (!error.message.includes('navigation')) errors.push(error.message); });
  const html=read('login-security.html').replace(/<!-- LOGIN_\w+ -->/g,'');
  const dom=new JSDOM(html,{url:'http://localhost:8001/login',runScripts:'outside-only',virtualConsole});
  const w=dom.window,d=w.document,calls=[],passkeys=[];
  let serial=0;
  t.after(()=>{w.dispatchEvent(new w.Event('pagehide'));w.close();assert.deepEqual(errors,[]);});
  d.documentElement.dataset.passkeyOrigin=origin;
  w.PublicKeyCredential={isConditionalMediationAvailable:async()=>conditional};
  const attempts=new Map();
  const state={initial, passkeyHandler};
  w.SiteSecurity={passkeyAvailable:()=>available,
    api:async(url,body,signal)=>{
      calls.push([url,body]);
      const override=await handler?.(url,body,signal);
      if(override!==undefined)return override;
      if(url.endsWith('/state'))return state.initial;
      if(url.endsWith('/start')){
        const attempt={flow_id:'flow-'+(++serial),username:body.username,step:body.autofill?'autofill':body.username==='key-user'?'passkey':'password'};
        attempts.set(attempt.flow_id,attempt);return attempt;
      }
      if(url==='/api/auth/login'){
        const attempt=attempts.get(body.flow_id);
        if(attempt.username==='plain')return {user:{username:'plain'},login:{step:'done'}};
        return {user:{username:attempt.username,security_limited:'mfa'},login:{...attempt,step:attempt.username==='key-user'?'passkey':'totp',totp:attempt.username!=='key-user',has_passkey:attempt.username==='key-user'}};
      }
      if(url.endsWith('/complete'))return {user:{username:'otp-user'}};
      if(url.endsWith('/recover'))return {user:{username:'key-user',security_limited:'recovery'}};
      return {ok:true};
    },
    passkey:async options=>{
      passkeys.push(options);
      if(state.passkeyHandler)return state.passkeyHandler(options);
      if(options.useBrowserAutofill)return new Promise((resolve,reject)=>options.signal.addEventListener('abort',()=>reject(new w.DOMException('cancelled','AbortError')),{once:true}));
      return {user:{username:'key-user'}};
    },
  };
  w.eval(read('login-security.js'));
  await tick();await tick();
  const el=id=>d.getElementById('login-'+id);
  const submit=()=>d.getElementById('login-form').dispatchEvent(new w.Event('submit',{cancelable:true}));
  const identify=async name=>{d.querySelector('[name="username"]').value=name;submit();await tick();await tick();};
  return {w,d,el,calls,passkeys,state,submit,identify};
}

test('one account-first entry shows only a username and no role selector or password',async t=>{
  const {d,el}=await page(t);
  assert.equal(el('name-field').hidden,false);
  assert.equal(el('password-field').hidden,true);
  assert.equal(d.querySelector('[name="password"]').disabled,true);
  assert.equal(d.getElementById('login-mode'),null);
  assert.equal(el('submit').textContent,'继续');
  assert.equal(d.activeElement,d.querySelector('[name="username"]'));
  assert.match(d.querySelector('[name="username"]').autocomplete,/username webauthn/);
});

test('a deferred controller waits for identity scripts while the document is interactive',async t=>{
  const dom=new JSDOM(read('login-security.html'),{url:'http://localhost:8001/login',runScripts:'outside-only'});
  const w=dom.window,d=w.document;
  t.after(()=>w.close());
  await tick();
  Object.defineProperty(d,'readyState',{value:'interactive',configurable:true});
  w.eval(read('login-security.js'));
  await tick();
  let calls=0;
  w.SiteSecurity={passkeyAvailable:()=>false,api:async()=>{calls++;return {step:'username'};}};
  d.dispatchEvent(new w.Event('DOMContentLoaded'));
  await tick();
  assert.equal(calls,1);
  assert.equal(d.getElementById('login-submit').disabled,false);
  assert.equal(d.activeElement,d.querySelector('[name="username"]'));
});

test('ordinary password account signs in without displaying MFA and clears its password',async t=>{
  const {d,el,calls,submit,identify}=await page(t);
  await identify('plain');
  assert.equal(el('username').textContent,'plain');
  assert.equal(el('password-field').hidden,false);
  assert.equal(d.querySelector('[name="username"]').readOnly,true);
  assert.equal(d.querySelector('[name="username"]').value,'plain');
  d.querySelector('[name="password"]').value='fixture-password';submit();await tick();await tick();
  const call=calls.find(([url])=>url==='/api/auth/login');
  assert.deepEqual({...call[1]},{flow_id:'flow-1',password:'fixture-password'});
  assert.equal(el('code-field').hidden,true);
  assert.equal(el('enter').getAttribute('href'),'/');
  assert(el('enter').hidden);
  assert(el('identity').hidden && el('submit').hidden);
  assert.equal(el('form').hasAttribute('aria-busy'),false);
  assert.equal(el('title').textContent,'验证成功');
  assert.equal(d.querySelector('[name="password"]').value,'');
});

test('only a stalled redirect offers the matching link after 15 seconds',async t=>{
  const {w,el,identify,submit}=await page(t,{handler:url=>url==='/api/auth/login'?{user:{must_change_password:true}}:undefined});
  await identify('plain');
  let delayed;
  w.setTimeout=(fn,ms)=>{delayed={fn,ms};return 1;};
  el('password').value='fixture';submit();await tick();
  assert.equal(delayed.ms,15000);
  assert(el('enter').hidden);
  assert.equal(el('description').textContent,'正在进入网站…');
  delayed.fn();
  assert(!el('enter').hidden);
  assert.match(el('description').textContent,/加载时间较长.*点击/);
  assert.equal(el('enter').getAttribute('href'),'/account?change_password=1');
});

test('leaving after passkey verification cancels the fallback timer',async t=>{
  const {w,el,identify,submit}=await page(t);
  await identify('key-user');
  const timers=new Map();
  w.setTimeout=(fn,ms)=>{timers.set(1,ms);return 1;};
  w.clearTimeout=id=>timers.delete(id);
  submit();await tick();
  assert.equal(timers.get(1),15000);
  w.dispatchEvent(new w.Event('pagehide'));
  assert.equal(timers.size,0);
  assert(el('enter').hidden);
});

test('resuming required security setup uses the same success view and restricted destination',async t=>{
  const {el}=await page(t,{initial:{step:'setup',username:'manager'}});
  assert.equal(el('enter').getAttribute('href'),'/account#security');
  assert(el('enter').hidden && el('submit').hidden);
});

test('an alternate address only shows domain help for an account that uses passkeys',async t=>{
  const {el,identify,passkeys}=await page(t,{origin:'https://example.com',conditional:true});
  assert(el('origin-hint').hidden);
  await identify('plain');
  assert(el('origin-hint').hidden && el('alternative').hidden && el('recover').hidden);
  el('change').click(); await tick();
  await identify('key-user');
  assert(!el('origin-hint').hidden);
  assert.equal(el('origin-link').href,'https://example.com/login');
  assert(!el('password-field').hidden);
  el('change').click(); await tick();
  assert(el('origin-hint').hidden);
  assert.equal(passkeys.length,0);
});

test('password then TOTP stays in the login card with paste normalization and no second password request',async t=>{
  const {w,d,el,calls,submit,identify}=await page(t);
  await identify('otp-user');
  d.querySelector('[name="password"]').value='fixture-password';submit();await tick();await tick();
  assert.equal(el('code-field').hidden,false);
  assert.equal(el('password-field').hidden,true);
  const code=d.querySelector('[name="totp_code"]');
  assert.equal(d.activeElement,code);
  code.value='123 456';code.dispatchEvent(new w.Event('input'));
  assert.equal(code.value,'123456');submit();await tick();
  assert.equal(calls.filter(([url])=>url==='/api/auth/login').length,1);
  assert.deepEqual({...calls.find(([url])=>url.endsWith('/complete'))[1]},{flow_id:'flow-1',code:'123456'});
  assert.equal(code.value,'');
});

test('passkey is an explicit account-bound action with a password fallback',async t=>{
  const {d,el,passkeys,submit,identify}=await page(t);
  await identify('key-user');
  assert.equal(el('passkey-hint').hidden,false);
  assert.equal(el('alternative').textContent,'使用密码登录');
  assert.equal(passkeys.length,0,'identifying an account must not open a modal');
  el('alternative').click();
  assert.equal(el('password-field').hidden,false);
  el('alternative').click();submit();await tick();
  assert.equal(passkeys[0].flow_id,'flow-1');
  assert.equal(passkeys[0].purpose,'login');
  assert.equal(el('enter').getAttribute('href'),'/');
});

test('recovery first verifies the password and can enter only the rebinding page',async t=>{
  const {d,el,submit,identify,calls}=await page(t);
  await identify('key-user');el('recover').click();
  assert.equal(el('password-field').hidden,false);
  d.querySelector('[name="password"]').value='fixture-password';submit();await tick();
  assert.equal(el('recovery-field').hidden,false);
  d.querySelector('[name="recovery_code"]').value='fixture-recovery';submit();await tick();
  assert.equal(calls.find(([url])=>url.endsWith('/recover'))[1].flow_id,'flow-1');
  assert.equal(el('enter').getAttribute('href'),'/account#security');
  assert.equal(d.querySelector('[name="recovery_code"]').value,'');
});

test('repeated submits make one request and failures permit a retry without retaining the password',async t=>{
  let release;
  const {d,el,submit,identify,calls}=await page(t,{handler:(url)=>url==='/api/auth/login'?new Promise(resolve=>{release=resolve;}):undefined});
  await identify('plain');d.querySelector('[name="password"]').value='bad';submit();submit();await tick();
  assert.equal(calls.filter(([url])=>url==='/api/auth/login').length,1);
  assert.equal(el('submit').disabled,true);
  // Reject through a second fixture to exercise the same guarded request path.
  release({user:{username:'plain'},login:{step:'done'}});await tick();
  const failure=Object.assign(new Error('用户名或密码错误'),{status:401,code:'credentials_invalid'});
  const p=await page(t,{handler:url=>{if(url==='/api/auth/login')throw failure;}});
  await p.identify('plain');p.d.querySelector('[name="password"]').value='bad';p.submit();await tick();
  assert.equal(p.el('error').textContent,failure.message);
  assert.equal(p.d.querySelector('[name="password"]').value,'');
  assert.equal(p.el('submit').disabled,false);
  assert.equal(p.el('password-field').hidden,false);
  assert(p.el('enter').hidden);
  p.el('password').dispatchEvent(new p.w.Event('input',{bubbles:true}));
  assert.equal(p.el('error').textContent,'');
});

test('switching accounts ignores a late password response and cancels the old flow',async t=>{
  let release;
  const {d,el,identify,submit,calls}=await page(t,{handler:url=>url==='/api/auth/login'?new Promise(resolve=>{release=resolve;}):undefined});
  await identify('plain');d.querySelector('[name="password"]').value='fixture';submit();await tick();
  el('change').click();await tick();
  assert.equal(d.querySelector('[name="username"]').value,'');
  await identify('other-user');
  release({user:{username:'plain'},login:{step:'done'}});await tick();
  assert.equal(el('username').textContent,'other-user');
  assert.equal(el('enter').hidden,true);
  assert.ok(calls.some(([url,body])=>url.endsWith('/cancel')&&body.flow_id==='flow-1'));
});

test('refresh resumes only the server-approved MFA step and expiry returns to username',async t=>{
  const failure=Object.assign(new Error('登录步骤已失效'),{code:'login_flow_expired',status:403});
  const {d,el,submit}=await page(t,{initial:{flow_id:'resumed',username:'otp-user',step:'totp',totp:true,has_passkey:false},handler:url=>{if(url.endsWith('/complete'))throw failure;}});
  assert.equal(el('code-field').hidden,false);
  d.querySelector('[name="totp_code"]').value='123456';submit();await tick();
  assert.equal(el('name-field').hidden,false);
  assert.equal(el('error').textContent,failure.message);
  assert.equal(d.querySelector('[name="totp_code"]').value,'');
});

test('unsupported passkeys fall back before the password and retain recovery after it',async t=>{
  const {d,el,identify,submit}=await page(t,{available:false});
  await identify('key-user');
  assert.equal(el('password-field').hidden,false);
  d.querySelector('[name="password"]').value='fixture';submit();await tick();
  assert.equal(el('passkey-hint').hidden,false);
  assert.equal(el('submit').disabled,true);
  assert.equal(el('recover').hidden,false);
  el('recover').click();assert.equal(el('recovery-field').hidden,false);
});

test('conditional autofill is nonblocking and manual identification cancels its attempt',async t=>{
  const {passkeys,identify,el}=await page(t,{conditional:true});
  assert.equal(passkeys.length,1);
  assert.equal(passkeys[0].useBrowserAutofill,true);
  assert.equal(el('submit').disabled,false);
  await identify('plain');
  assert.equal(passkeys[0].signal.aborted,true);
  assert.equal(el('username').textContent,'plain');
  assert.equal(el('password-field').hidden,false);
});

test('optional passkey discovery failures do not prompt password users',async t=>{
  for (const stage of ['start','options']) {
    const fail=()=>{throw Object.assign(new Error('unavailable'),{status:503});};
    const {el,identify}=await page(t,{conditional:true,handler:(_,body)=>{
      if (stage==='start' && body?.autofill) fail();
    },passkeyHandler:fail});
    assert.equal(el('error').textContent,'');
    await identify('plain');
    assert(!el('password-field').hidden);
  }
});

test('an expired autofill challenge gives a recoverable message instead of silently doing nothing',async t=>{
  const {el,identify}=await page(t,{conditional:true,passkeyHandler:async()=>{
    throw Object.assign(new Error('expired'),{status:403,code:'login_flow_expired',credentialSubmitted:true});
  }});
  assert.match(el('error').textContent,/已过期.*输入用户名/);
  assert.equal(el('submit').disabled,false);
  await identify('plain');
  assert.equal(el('password-field').hidden,false);
  assert.equal(el('error').textContent,'');
});

test('formatted OTP paste fills all six digits without submitting', async t => {
  const {w,el,calls}=await page(t);
  const paste=new w.Event('paste',{cancelable:true});
  paste.clipboardData={getData:()=> '012 345'};
  const input=el('code-field').querySelector('input');
  const count=calls.length;
  input.dispatchEvent(paste);
  assert.equal(input.value,'012345');
  assert.equal(calls.length,count);
});

test('whitespace never allocates an account login flow', async t => {
  const {identify,calls,el}=await page(t);
  await identify('   ');
  assert.equal(el('error').textContent,'请输入用户名');
  assert.ok(!calls.some(([url])=>url.endsWith('/start')));
});
