const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const read = name => fs.readFileSync(path.join(__dirname, '../../mailapi_shared/static', name), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

function setup(t, {enabled = true, state = {}, api} = {}) {
  const dom = new JSDOM(read('account-profile.html'), {url:'http://localhost:8001/account', runScripts:'outside-only'});
  t.after(() => dom.window.close());
  const w = dom.window, d = w.document, calls = [];
  if (enabled) d.documentElement.dataset.accountSecurity = 'enabled';
  w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  w.HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new w.Event('close')); };
  Object.defineProperty(w, 'isSecureContext', {value:true});
  w.PublicKeyCredential = function () {};
  Object.defineProperty(w.navigator, 'credentials', {value:{}});
  w.eval(read('vendor/passkeys/passkeys.js'));
  const status = {enabled:true, limited:null, required:false, enforced:false, passkeys:[], has_passkey:false, totp:false, password_allowed:true, recovery_remaining:0, origin:'http://localhost:8001', ...state};
  w.fetch = async (url, options = {}) => {
    const body = options.body ? JSON.parse(options.body) : undefined;
    calls.push({url, body, options});
    const data = api ? await api(url, body) : url === '/api/auth/security' ? status : {verification_ticket:'one-use-proof'};
    return {ok:true, json:async () => data};
  };
  w.eval(read('account-identity.js'));
  return {w, d, calls, status, el:id => d.getElementById(id)};
}

async function recoveryDownload(t) {
  const values = ['11111111-22222222-33333333-44444444', 'aaaaaaaa-bbbbbbbb-cccccccc-dddddddd'];
  const expected = [...values], downloads = [], blobs = [], revoked = [];
  let status;
  const app = setup(t, {state:{enforced:true, totp:true, recovery_remaining:10}, api:async url =>
    url === '/api/auth/security/manage' ? {recovery_codes:values} : status});
  status = app.status;
  const {w,d,el} = app;
  el('profile-username').textContent = 'fixture-user';
  w.SiteSecurity.confirmIdentity = async () => ({verification_ticket:'fixture-proof'});
  w.Blob = Blob;
  w.URL.createObjectURL = blob => { blobs.push(blob); return `blob:fixture-${blobs.length}`; };
  w.URL.revokeObjectURL = url => revoked.push(url);
  w.HTMLAnchorElement.prototype.dispatchEvent = function() {
    downloads.push({href:this.href, filename:this.download});
    return true;
  };
  w.eval(read('account-security.js')); await tick();
  el('security-regenerate').click(); await tick(); await tick();
  return {...app, expected, values, downloads, blobs, revoked, dialog:d.querySelector('.account-security-dialog')};
}

test('recovery download contains the shown codes and account instructions without new requests or storage', async t => {
  const {w,d,calls,dialog,expected,values,downloads,blobs,revoked} = await recoveryDownload(t);
  assert.ok(dialog.open);
  assert.equal(dialog.querySelector('pre').textContent,expected.join('\n'));
  assert.ok(values.every(value => value === ''),'the response array is cleared after rendering');
  const requestsBefore = calls.length;
  const download = dialog.querySelector('[data-download-codes]');
  assert.equal(download.type,'button'); download.click();
  assert.equal(downloads.length,1);
  assert.match(downloads[0].filename,/^MILVLG-recovery-codes-localhost-8001-\d{4}-\d\d-\d\d\.txt$/);
  assert.equal(blobs[0].type,'text/plain;charset=utf-8');
  const text = await blobs[0].text();
  for(const code of expected) assert.ok(text.includes(code));
  assert.match(text,/网站：http:\/\/localhost:8001/);
  assert.match(text,/账户：fixture-user/);
  assert.match(text,/网站密码/); assert.match(text,/旧验证方式和整批旧恢复码会失效/);
  assert.doesNotMatch(text,/fixture-proof/);
  assert.equal(calls.length,requestsBefore);
  assert.equal(w.localStorage.length,0); assert.equal(w.sessionStorage.length,0);
  assert.equal(dialog.querySelector('input[type="checkbox"]').checked,false);
  assert.equal(dialog.open,true,'starting a download does not acknowledge successful saving');
  const leaving = () => w.dispatchEvent(new w.Event('beforeunload', {cancelable:true}));
  assert.equal(leaving(),false);
  dialog.querySelector('form').dispatchEvent(new w.Event('submit', {cancelable:true}));
  assert(dialog.open);
  assert.equal(w.AccountSecurity.canLeave(),false);
  download.click(); assert.deepEqual(revoked,['blob:fixture-1']);
  assert.equal(dialog.querySelectorAll('a[download]').length,0);
  dialog.querySelector('input').checked = true;
  assert.equal(leaving(),false);
  dialog.querySelector('form').requestSubmit();
  await tick();
  assert.equal(leaving(),true);
  assert.equal(w.AccountSecurity.canLeave(),true);
  assert.deepEqual(revoked,['blob:fixture-1','blob:fixture-2']);
  assert.equal(d.querySelector('.account-security-dialog'),null);
  assert.ok(expected.every(code => !d.body.textContent.includes(code)));
});

test('failed recovery download preserves the shown codes for retry and does not auto-confirm saving', async t => {
  const {w,dialog,expected,downloads} = await recoveryDownload(t);
  const create = w.URL.createObjectURL;
  w.URL.createObjectURL = () => { throw new Error('unavailable'); };
  dialog.querySelector('[data-download-codes]').click();
  assert.equal(downloads.length,0);
  assert.match(dialog.querySelector('[data-download-message]').textContent,/未能发起下载/);
  assert.equal(dialog.querySelector('[data-download-message]').dataset.error,'true');
  assert.equal(dialog.querySelector('pre').textContent,expected.join('\n'));
  assert.equal(dialog.querySelector('input').checked,false);
  assert.equal(dialog.open,true);
  w.URL.createObjectURL = create;
  dialog.querySelector('[data-download-codes]').click();
  assert.equal(downloads.length,1);
  assert.equal(dialog.querySelector('[data-download-message]').dataset.error,'false');
});

test('leaving the account page clears recovery code text and revokes its temporary download', async t => {
  const {w,d,dialog,revoked,expected} = await recoveryDownload(t);
  dialog.querySelector('[data-download-codes]').click();
  w.dispatchEvent(new w.Event('pagehide'));
  assert.deepEqual(revoked,['blob:fixture-1']);
  assert.equal(d.querySelector('.account-security-dialog'),null);
  assert.ok(expected.every(code => !d.body.textContent.includes(code)));
});

test('fresh identity confirmation returns only a one-use proof and clears entered passwords', async t => {
  const {w,d,calls} = setup(t);
  const result = w.SiteSecurity.confirmIdentity('profile.update', '请确认身份'); await tick();
  const dialog = d.querySelector('.account-identity-dialog'), input = dialog.querySelector('input');
  input.value = 'fixture-password';
  dialog.querySelector('form').dispatchEvent(new w.Event('submit', {cancelable:true}));
  const verified = await result;
  assert.equal(verified.verification_ticket, 'one-use-proof');
  assert.equal(verified.current_password, undefined);
  assert.equal(input.value, '');
  assert.equal(d.querySelector('.account-identity-dialog'), null);
  assert.equal(calls.at(-1).body.purpose, 'profile.update');
  assert.equal(w.localStorage.length, 0);
  assert.equal(w.sessionStorage.length, 0);
});

test('strong accounts offer passkeys and authenticator but never a password-only bypass', async t => {
  const {w,d} = setup(t, {state:{enforced:true, has_passkey:true, totp:true, password_allowed:false}});
  const abort = new w.AbortController();
  const result = w.SiteSecurity.confirmIdentity('bank.reveal', '确认身份', {signal:abort.signal}); await tick();
  const dialog = d.querySelector('.account-identity-dialog');
  assert.match(dialog.textContent, /通行密钥/);
  assert.match(dialog.textContent, /验证器/);
  assert.doesNotMatch(dialog.querySelector('[data-methods]').textContent, /使用密码/);
  [...dialog.querySelectorAll('button')].find(button => button.textContent === '使用验证器').click();
  const input = dialog.querySelector('input'); input.value = '123456';
  abort.abort();
  assert.equal(await result, null); assert.equal(input.value, '');
  assert.equal(d.querySelector('.account-identity-dialog'), null);
});

test('cancelled verification sends no credential request and page exit clears the dialog', async t => {
  const {w,d,calls} = setup(t);
  const result = w.SiteSecurity.confirmIdentity('finance', '确认身份'); await tick();
  d.querySelector('.account-identity-dialog input').value = 'private-fixture';
  w.dispatchEvent(new w.Event('pagehide'));
  assert.equal(await result, null);
  assert.equal(calls.length, 1);
  assert.equal(d.querySelector('.account-identity-dialog'), null);
});

test('native passkey exchange decodes options and never includes a website password', async t => {
  const {w,calls} = setup(t, {api:async url => url.endsWith('/options') ? {challenge_id:'challenge', publicKey:{challenge:'AQID', rpId:'localhost', userVerification:'required', allowCredentials:[{id:'BAUG', type:'public-key'}]}} : {verification_ticket:'signed-proof'}});
  w.navigator.credentials.get = async ({publicKey}) => {
    assert.equal(publicKey.userVerification, 'required');
    assert.equal(publicKey.challenge.byteLength, 3);
    return {id:'BAUG', rawId:new Uint8Array([4,5,6]).buffer, type:'public-key', response:{clientDataJSON:new Uint8Array([1]).buffer, authenticatorData:new Uint8Array([2]).buffer, signature:new Uint8Array([3]).buffer}, getClientExtensionResults:() => ({})};
  };
  assert.equal((await w.SiteSecurity.passkey({purpose:'finance'})).verification_ticket, 'signed-proof');
  assert.equal(calls[0].body.purpose, 'finance');
  assert.equal(calls[1].body.credential.response.signature, 'Aw');
  assert.equal(calls[1].body.password, undefined);
  const fetch = w.fetch;
  w.fetch = (url,options) => url.endsWith('/verify')
    ? {ok:false,status:403,json:async () => ({code:'verification_expired'})} : fetch(url,options);
  await assert.rejects(w.SiteSecurity.passkey(), {code:'verification_expired',credentialSubmitted:true});
});

test('maintained browser adapter preserves registration requirements and cancellation', async t => {
  const {w,calls} = setup(t, {api:async url => url.endsWith('/options') ? {challenge_id:'challenge', publicKey:{challenge:'AQID',rp:{id:'localhost',name:'MILVLG'},user:{id:'AQID',name:'alice',displayName:'alice'},pubKeyCredParams:[{type:'public-key',alg:-7}],authenticatorSelection:{userVerification:'required',residentKey:'required'}}} : {ok:true}});
  let nativeSignal;
  w.navigator.credentials.create = ({publicKey,signal}) => {
    assert.equal(publicKey.authenticatorSelection.userVerification,'required');
    assert.equal(publicKey.authenticatorSelection.residentKey,'required');
    assert.equal(publicKey.user.id.byteLength,3);
    nativeSignal = signal;
    return new Promise((resolve,reject) => signal.addEventListener('abort',() => reject(new w.DOMException('cancelled','AbortError'))));
  };
  const abort = new w.AbortController();
  const pending = w.SiteSecurity.passkey({purpose:'register',signal:abort.signal});
  await tick(); abort.abort();
  await assert.rejects(pending);
  assert.ok(nativeSignal.aborted);
  assert.equal(calls.filter(call => call.url.endsWith('/verify')).length,0);
});

test('domain errors are actionable and native verification failures never reach the server', async t => {
  const {w,calls} = setup(t, {api:async () => ({challenge_id:'challenge',origin:'http://localhost:8001',publicKey:{challenge:'AQID',rpId:'localhost',userVerification:'required'}})});
  w.navigator.credentials.get = async () => { throw new w.DOMException('This is an invalid domain.','SecurityError'); };
  await assert.rejects(w.SiteSecurity.passkey(), /localhost:8001/);
  assert.equal(calls.filter(call => call.url.endsWith('/verify')).length,0);
});

test('IP-based preview explains the canonical URL and prevents consuming an enrollment proof', async t => {
  const {w,el,calls} = setup(t,{state:{origin_matches:false}});
  const ready=[]; w.WorkspacePage={waitUntil:promise=>ready.push(promise)};
  w.eval(read('account-security.js')); await Promise.all(ready);
  assert.equal(el('security-add-passkey').disabled,true);
  assert.match(el('security-passkey-support').textContent,/127\.0\.0\.1/);
  assert.equal(el('security-canonical-link').href,'http://localhost:8001/account#security');
  el('security-add-passkey').click();
  assert.equal(calls.length,1);
});

test('unavailable passkey devices get an actionable fallback instead of starting a failed ceremony', async t => {
  const {w,calls} = setup(t);
  w.PublicKeyCredential = undefined;
  await assert.rejects(w.SiteSecurity.passkey(), /localhost/);
  assert.equal(calls.length, 0);
});

test('test feature stays hidden when disabled or in another user read-only preview', async t => {
  const {w,el,calls} = setup(t, {enabled:false});
  w.eval(read('account-security.js'));
  assert.equal(el('security').hidden, true); assert.equal(calls.length, 0);
  w.document.documentElement.dataset.accountSecurity = 'enabled';
  w.document.documentElement.dataset.userPreviewId = 'other-user';
  w.eval(read('account-security.js'));
  assert.equal(el('security').hidden, true); assert.equal(calls.length, 0);
});

test('binding QR and setup secret disappear completely on closing, without changing an existing factor', async t => {
  const {w,d,el,calls} = setup(t, {state:{required:true, limited:'setup'}, api:async url => {
    if (url === '/api/auth/security') return {required:true, limited:'setup', password_allowed:true, passkeys:[], has_passkey:false, totp:false, origin:'http://localhost:8001'};
    if (url.endsWith('/totp/options')) return {setup_id:'pending', secret:'FIXTURE-SETUP-SECRET', qr:'data:image/png;base64,AQID'};
    return {verification_ticket:'proof'};
  }});
  const startup = []; w.WorkspacePage = {waitUntil:p => startup.push(p)};
  w.SiteSecurity.confirmIdentity = async () => ({verification_ticket:'proof'});
  w.eval(read('account-security.js')); await Promise.all(startup);
  el('security-add-totp').focus();
  el('security-add-totp').click(); await tick();
  const view = d.querySelector('.account-security-dialog');
  assert.ok(view.open); assert.match(view.textContent, /FIXTURE-SETUP-SECRET/);
  assert.equal(d.getElementById(view.getAttribute('aria-labelledby')).textContent,'绑定验证器');
  assert.ok(d.getElementById(view.getAttribute('aria-describedby')));
  assert.equal(w.AccountSecurity.canLeave(), false);
  view.querySelector('[aria-label="关闭窗口"]').click();
  assert.equal(d.querySelector('.account-security-dialog'), null);
  assert.doesNotMatch(d.body.textContent, /FIXTURE-SETUP-SECRET/);
  assert.equal(w.AccountSecurity.canLeave(), true);
  assert.equal(d.activeElement,el('security-add-totp'));
  assert.ok(!calls.some(call => call.url.endsWith('/totp/verify')));
});

test('duplicate code submissions are ignored and recovery sessions only show rebinding actions', async t => {
  let release;
  const {w,el,calls} = setup(t, {state:{limited:'mfa', totp:true, password_allowed:false}, api:async url => {
    if (url === '/api/auth/security') return {limited:'mfa', totp:true, passkeys:[], has_passkey:false, origin:'http://localhost:8001'};
    return new Promise(resolve => { release = resolve; });
  }});
  const startup = []; w.WorkspacePage = {waitUntil:p => startup.push(p)};
  w.eval(read('account-security.js')); await Promise.all(startup);
  assert.equal(el('security-pending').hidden, false);
  assert.equal(el('security-methods').hidden, true);
  const form = el('security-login-code'); form.querySelector('input').value = '123456';
  form.dispatchEvent(new w.Event('submit', {cancelable:true}));
  form.dispatchEvent(new w.Event('submit', {cancelable:true})); await tick();
  assert.equal(calls.filter(call => call.url.endsWith('/complete')).length, 1);
  release({}); await tick();
  assert.equal(form.querySelector('input').value, '');
});

test('pending second factor does not open a blocking initial-password dialog and explains guarded navigation', async t => {
  const {w,d,el} = setup(t);
  w.fetch = async () => ({ok:true, json:async () => ({user:{id:'fixture',username:'alice',role:'manager',must_change_password:true,security_limited:'mfa'},groups:[]})});
  w.HTMLElement.prototype.scrollIntoView = function () {};
  w.eval(read('session.js')); await tick();
  assert.equal(d.querySelector('dialog[open]'), null);
  assert.ok([...d.querySelectorAll('[data-password]')].every(button => button.disabled));
  const link = d.createElement('a'); link.href = '/test-features#view-finance'; link.textContent = '财务'; d.body.append(link);
  const event = new w.MouseEvent('click', {bubbles:true,cancelable:true});
  link.dispatchEvent(event);
  assert.equal(event.defaultPrevented, true);
  assert.match(el('security-status').textContent, /请先完成/);
  w.dispatchEvent(new w.CustomEvent('test:session', {detail: {
    user: {id:'fixture', username:'alice', role:'manager', must_change_password:false}, groups:[],
  }}));
  for (const button of d.querySelectorAll('[data-password]')) {
    assert.equal(button.disabled, false);
    assert.notEqual(button.title, '请先完成账户安全验证');
  }
});

test('only the latest concurrent confirmation may open a credential dialog', async t => {
  const {w,d} = setup(t);
  const first = w.SiteSecurity.confirmIdentity('bank.reveal', '第一项');
  const second = w.SiteSecurity.confirmIdentity('profile.update', '第二项');
  await tick();
  assert.equal(await first, null);
  assert.equal(d.querySelectorAll('.account-identity-dialog').length, 1);
  assert.match(d.querySelector('.account-identity-dialog').textContent, /第二项/);
  d.querySelector('.account-identity-dialog [data-cancel]').click();
  assert.equal(await second, null);
});

test('IP login page gives a canonical link without opening the device or consuming a challenge', async t => {
  const dom=new JSDOM(read('login.html'),{url:'http://127.0.0.1:8001/login',runScripts:'outside-only'});
  const w=dom.window;
  t.after(()=>w.close());
  w.document.documentElement.dataset.accountSecurity='enabled';
  w.document.documentElement.dataset.passkeyOrigin='http://localhost:8001';
  Object.defineProperty(w,'isSecureContext',{value:true});
  w.PublicKeyCredential=function(){};
  Object.defineProperty(w.navigator,'credentials',{value:{}});
  w.fetch=()=>{throw new Error('Domain guidance must not allocate a challenge');};
  w.eval(read('vendor/passkeys/passkeys.js'));
  w.eval(read('account-identity.js'));
  const button=[...w.document.querySelectorAll('button')].find(node=>node.textContent==='使用通行密钥登录');
  assert.equal(button.disabled,true);
  assert.equal(w.document.querySelector('.passkey-domain-hint a').href,'http://localhost:8001/login');
});

test('a cancelled recovery download never reports success or clears the codes', async t => {
  const {w,dialog,expected} = await recoveryDownload(t);
  w.HTMLAnchorElement.prototype.dispatchEvent = () => false;
  dialog.querySelector('[data-download-codes]').click();
  assert.equal(dialog.querySelector('[data-download-message]').dataset.error, 'true');
  assert.equal(dialog.querySelector('pre').textContent, expected.join('\n'));
  assert.equal(dialog.querySelector('input').checked, false);
});

test('a stalled security read times out in Chinese and supports manual retry', async t => {
  const {w,el} = setup(t);
  const real = w.fetch, set = w.setTimeout;
  w.setTimeout = (fn, delay) => set(fn, delay === 15000 ? 1 : delay);
  w.fetch = (_, {signal}) => new Promise((resolve, reject) =>
    signal.addEventListener('abort', () => reject(new w.DOMException('cancelled','AbortError'))));
  w.eval(read('account-security.js'));
  await new Promise(resolve => setTimeout(resolve, 30));
  assert.match(el('security-status').textContent, /超时/);
  assert.equal(el('security-retry').hidden, false);
  w.fetch = real;
  el('security-retry').click(); await tick();
  assert.equal(el('security-retry').hidden, true);
  assert.equal(el('security-methods').hidden, false);
});

test('offline writes are never replayed and caller cancellation is not a network failure', async t => {
  const {w} = setup(t);
  let attempts = 0;
  w.fetch = async () => { attempts++; throw new w.TypeError('Failed to fetch'); };
  await assert.rejects(w.SiteSecurity.api('/api/auth/security/manage',{}), /网络.*确认/);
  const abort = new w.AbortController();
  abort.abort();
  await assert.rejects(w.SiteSecurity.api('/api/auth/security',undefined,abort.signal), {name:'AbortError'});
  assert.equal(attempts, 1);
});

for (const limited of ['setup','recovery','mfa']) {
  test('restricted account shows only the required step: '+limited, async t => {
    const {w,d,el} = setup(t, {state:{limited, required:true, totp:limited==='mfa'}});
    w.eval(read('account-security.js')); await tick();
    assert.equal(el('security-steps').hidden, limited==='mfa');
    assert.equal(el('security-methods').hidden, limited==='mfa');
    assert.equal(el('security-pending').hidden, limited!=='mfa');
    assert(el('security-recovery-section').hidden);
    assert(el('security-optional').hidden);
    assert(el('security-admin-recovery').hidden);
    assert.equal(d.querySelector('.account-page').dataset.limited, limited);
  });
}

test('optional security settings load only on demand and never take over the current tab', async t => {
  let resolveSettings;
  const pending = new Promise(resolve => { resolveSettings = resolve; });
  const {w,d,el,calls,status} = setup(t, {api:async url => url === '/api/auth/security' ? pending :
    {user:{username:'fixture',role:'user'},groups:[],finance:{editable:true}}});
  const startup = [];
  w.WorkspacePage = {url:w.location.href, waitUntil:p => startup.push(p)};
  w.eval(read('account-profile.js')); w.eval(read('account-security.js')); await tick();
  const reads = () => calls.filter(call => call.url === '/api/auth/security').length;
  const visit = hash => w.WorkspacePage.prepare(new w.URL('/account'+hash,w.location.href));
  await visit(''); await visit('#finance'); await visit('#devices');
  assert.equal(reads(),0);
  await Promise.all(startup);
  await visit('#security'); await visit('#finance'); await visit('#security'); await visit('#personal');
  assert.equal(reads(),1);
  resolveSettings(status); await tick();
  assert(el('security').hidden);
  assert.equal(d.querySelector('dialog[open]'),null);
  await visit('#security');
  assert.equal(reads(),1);
  assert.match(el('security-policy').textContent,/可继续使用密码/);
  assert(!el('security-add-totp').closest('[hidden]'));
  assert(!el('security-add-passkey').closest('[hidden]'));
  assert(el('security-steps').hidden && el('security-recovery-section').hidden);
});

test('account navigation hides financial data on leave and guides restricted users to security', async t => {
  const user = {username:'fixture', role:'manager'};
  const {w,d,el} = setup(t, {api:async () => ({user, groups:[], finance:{editable:true,has_bank_card:true,bank_card_masked:'•••• 6789'}})});
  w.eval(read('account-profile.js')); await tick();
  const active = () => d.querySelector('.account-settings-nav [aria-current=page]').hash;
  assert.equal(active(), '#personal');
  w.location.hash = '#finance'; w.dispatchEvent(new w.Event('hashchange'));
  assert.equal(active(), '#finance');
  el('profile-card-view').textContent = 'visible';
  w.location.hash = '#security'; w.dispatchEvent(new w.Event('hashchange'));
  assert.equal(active(), '#security');
  assert.equal(el('profile-card-view').textContent, '•••• 6789');
  assert(el('profile-card-view').closest('section').hidden);
  w.AccountProfile.setLimited('setup');
  w.location.hash = '#personal'; w.dispatchEvent(new w.Event('hashchange'));
  assert(!el('security').hidden);
  assert(d.querySelector('.account-settings-nav').hidden);
});

test('devices list refresh, cancellation and confirmed sign-out keep the current browser', async t => {
  const items = [{current:true, id:'here',created_at:null},{current:false,id:'elsewhere',created_at:1800000000}];
  const {w,el,calls} = setup(t, {api:async (url,body) => {
    if (url.endsWith('/revoke')) {
      assert.deepEqual(body,{target:'others',verification_ticket:'proof'});
      items.pop(); return {revoked:1};
    }
    return {items};
  }});
  el('devices').hidden = false;
  w.eval(read('account-devices.js')); await tick();
  assert.equal(el('device-list').children.length, 2);
  assert.match(el('device-list').textContent,/当前登录/);
  assert.match(el('device-list').textContent,/未知/);
  w.SiteSecurity.confirmIdentity = async () => null;
  el('device-revoke-others').click(); await tick();
  assert.equal(calls.length,1);
  w.SiteSecurity.confirmIdentity = async (purpose,message,options) => {
    assert.equal(purpose,'sessions.revoke'); assert.equal(options.target,'others');
    return {verification_ticket:'proof'};
  };
  el('device-revoke-others').click(); el('device-revoke-others').click(); await tick();
  assert.equal(calls.filter(call=>call.url.endsWith('/revoke')).length,1);
  assert.equal(el('device-list').children.length, 1);
  assert(el('device-revoke-others').disabled);
  assert.match(el('device-status').textContent,/退出/);
});

test('single sign-out displays the device, confirms the same target and never offers the current session', async t => {
  const items = [
    {current:true, id:'here', browser:'Safari', os:'macOS', created_at:1800000000, last_active_at:1800000400},
    {current:false, id:'second', browser:'Edge', os:'Windows', created_at:1799999000, last_active_at:1800000300},
    {current:false, id:'old'},
  ];
  const {w,el,calls} = setup(t, {api:async (url,body) => {
    if (url.endsWith('/revoke')) {
      assert.deepEqual(body, {target:'second', verification_ticket:'single-proof'});
      items.splice(1,1);
      return {revoked:1};
    }
    return {items};
  }});
  el('devices').hidden = false;
  w.eval(read('account-devices.js')); await tick();
  const list = el('device-list');
  assert.equal(list.children[0].querySelector('button'), null);
  assert.match(list.children[1].textContent, /Edge.*Windows/);
  assert.match(list.children[1].textContent, /最近活动/);
  assert.match(list.children[2].textContent, /未知/);
  const button = list.children[1].querySelector('button');
  w.SiteSecurity.confirmIdentity = async () => null;
  button.click(); await tick();
  assert.equal(calls.length, 1);
  w.SiteSecurity.confirmIdentity = async (purpose, message, options) => {
    assert.equal(purpose, 'sessions.revoke');
    assert.match(message, /Edge.*Windows/);
    assert.equal(options.target, 'second');
    return {verification_ticket:'single-proof'};
  };
  button.click(); button.click(); el('device-revoke-others').click(); await tick();
  assert.equal(calls.filter(call => call.url.endsWith('/revoke')).length, 1);
  assert.equal(list.children.length, 2);
  assert.doesNotMatch(list.textContent, /Edge/);
  assert(!el('device-revoke-others').disabled);
});

test('a login which expires during verification is removed without retrying sign-out', async t => {
  const items = [{current:true,id:'here'}, {current:false,id:'gone'}];
  const {w,el,calls} = setup(t, {api:async () => ({items})});
  el('devices').hidden = false;
  w.eval(read('account-devices.js')); await tick();
  w.SiteSecurity.confirmIdentity = async () => ({verification_ticket:'one-use'});
  const api = w.SiteSecurity.api;
  let attempts = 0;
  w.SiteSecurity.api = async (url, body, signal) => {
    if (!url.endsWith('/revoke')) return api(url, body, signal);
    attempts++;
    items.pop();
    throw Object.assign(new Error('gone'), {status:404});
  };
  el('device-list').querySelector('button').click(); await tick();
  assert.equal(attempts, 1);
  assert.equal(calls.length, 2);
  assert.match(el('device-status').textContent, /已失效/);
  assert.equal(el('device-list').children.length, 1);
  assert(el('device-revoke-others').disabled);
});

test('a failed profile request offers retry on the selected personal tab', async t => {
  let attempts = 0;
  const {w,el} = setup(t, {api:async () => {
    if (!attempts++) throw new Error('offline');
    return {user:{username:'fixture',role:'user'}, groups:[], finance:{editable:true}};
  }});
  w.eval(read('account-profile.js')); await tick();
  assert(!el('profile-retry').closest('[hidden]'));
  assert.match(el('profile-status').textContent,/网络/);
  el('profile-retry').click(); await tick();
  assert.equal(el('profile-username').textContent,'fixture');
  assert(el('profile-retry').hidden);
});

test('failed device list fetch shows no stale sessions and can be retried manually', async t => {
  let attempts = 0;
  const {w,el} = setup(t, {api:async () => {
    if (!attempts++) throw new Error('offline');
    return {items:[{current:true,id:'here',created_at:null}]};
  }});
  el('devices').hidden = false;
  w.eval(read('account-devices.js')); await tick();
  assert.match(el('device-status').textContent,/网络/);
  assert(el('device-revoke-others').disabled);
  assert.equal(el('device-list').children.length,0);
  el('device-refresh').click(); await tick();
  assert.equal(el('device-list').children.length,1);
  assert.match(el('device-status').textContent,/仅当前/);
});

test('restricted users can sign out or retry when security settings are offline', async t => {
  const {w,d,el} = setup(t, {api:async () => {throw new Error('offline');}});
  d.documentElement.dataset.securityLimited = 'setup';
  w.eval(read('account-profile.js')); w.eval(read('account-security.js')); await tick();
  assert(!el('security-retry').closest('[hidden]'));
  assert(!d.querySelector('.setup-logout').closest('[hidden]'));
  assert(el('security-methods').hidden);
  assert(d.querySelector('.account-settings-nav').hidden);
});
