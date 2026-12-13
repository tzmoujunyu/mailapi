const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const root = path.resolve(__dirname, '../../mailapi_shared/static');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

function page(t, file = 'index.html') {
  const dom = new JSDOM(read(file), {url: 'http://localhost/', runScripts: 'outside-only'});
  const w = dom.window, d = w.document;
  t.after(() => w.close());
  w.AbortSignal = AbortSignal;
  w.HTMLDialogElement.prototype.showModal = function() {this.open = true;};
  w.HTMLDialogElement.prototype.close = function() {this.open = false; this.dispatchEvent(new w.Event('close'));};
  Object.defineProperty(w, 'isSecureContext', {value:true});
  const calls = [], copied = [], state = {saved:0};
  w.navigator.clipboard = {async writeText(value) {copied.push(value);}};
  w.fetch = async (url, options) => {
    calls.push([url, options]);
    if (state.handler) return state.handler(url, options);
    return {ok:true, json:async () => url.endsWith('/start') ? {auth_url:'https://auth.example.test/login?state=fixture', target_email:'shared@example.test', expires_in:900, resumed:false} : {ok:true}};
  };
  w.eval(read('account-codex-auth.js'));
  const controller = w.setupAccountCodexAuth(async () => {state.saved++;});
  const account = {key:'account:one', login:'shared@example.test', revision:'revision-one', codex:[]};
  const el = id => d.getElementById('account-codex-' + id);
  const submit = id => el(id).dispatchEvent(new w.Event('submit', {cancelable:true}));
  return {w,d,calls,copied,state,controller,account,el,submit};
}

test('the same web login dialog submits to its public account from both existing pages', async t => {
  for (const file of ['index.html','admin.html']) {
    const view = page(t,file), {controller,account,el,calls,submit,state,copied} = view;
    controller.open(account); await tick();
    assert.equal(el('dialog').open,true);
    assert.equal(el('title').textContent,'授权 Codex');
    assert.match(el('target').textContent,/shared@example.test.*全站公共资源/);
    assert.equal(el('open').href,'https://auth.example.test/login?state=fixture');
    assert.deepEqual(JSON.parse(calls[0][1].body),{revision:'revision-one'});
    el('copy').click(); await tick();
    assert.deepEqual(copied,['https://auth.example.test/login?state=fixture']);
    el('callback').value='http://localhost:1455/auth/callback?state=fixture&code=fixture-code';
    submit('web-form'); await tick(); await tick();
    assert.equal(calls.at(-1)[0],'/api/accounts/gpt/account%3Aone/codex-oauth/complete');
    assert.match(JSON.parse(calls.at(-1)[1].body).callback_url,/fixture-code/);
    assert.equal(state.saved,1);
    assert.equal(el('dialog').open,false);
    assert.equal(el('callback').value,'');
    assert.equal(el('open').hasAttribute('href'),false);
  }
});

test('private login and file fallback stay on the selected group and account', async t => {
  const {controller,account,el,calls,submit,state} = page(t,'admin.html');
  const target = {...account,key:'group:a:account:one',private_group_id:'a',private_account_key:'account:one',private_group_name:'A组',codex:[{id:'workspace-a'}]};
  controller.open(target,'workspace-a'); await tick();
  assert.equal(calls[0][0],'/api/group-gpt/a/accounts/account%3Aone/codex-oauth/start');
  assert.deepEqual(JSON.parse(calls[0][1].body),{revision:'revision-one',codex_id:'workspace-a'});
  assert.match(el('target').textContent,/A组/);
  assert.equal(el('title').textContent,'重新授权 Codex');
  el('backup').open=true;
  Object.defineProperty(el('file'),'files',{configurable:true,value:[{size:20,text:async () => '{"fixture":"auth"}'}]});
  submit('file-form'); await tick(); await tick();
  assert.equal(calls.at(-1)[0],'/api/group-gpt/a/accounts/account%3Aone/codex-auth');
  assert.equal(calls.at(-1)[1].method,'PUT');
  assert.deepEqual(JSON.parse(calls.at(-1)[1].body),{revision:'revision-one',auth_json:'{"fixture":"auth"}'});
  assert.equal(state.saved,1);
  assert.ok(calls.every(([url]) => url.startsWith('/api/group-gpt/a/')));
});

test('closing and reopening resumes the original callback for public and private accounts', async t => {
  for (const [file, privatePool] of [['index.html',false],['admin.html',false],['admin.html',true]]) {
    const {w,controller,account,el,calls,submit,state} = page(t,file);
    const target = privatePool ? {...account,private_group_id:'a',private_account_key:account.key,private_group_name:'A组'} : account;
    let pending = 'original', starts = 0;
    state.handler = async (url, options) => {
      const payload = JSON.parse(options.body);
      if (url.endsWith('/start')) {
        if (payload.restart === true) pending = 'replacement';
        starts++;
        return {ok:true,json:async () => ({auth_url:`https://auth.example.test/login?state=${pending}`, expires_in:starts > 1 ? 425 : 900, resumed:starts > 1})};
      }
      return {ok:payload.callback_url.includes('state=' + pending + '&'),json:async () => ({detail:'授权链接已失效'})};
    };
    controller.open(target); await tick();
    el('callback').value='http://localhost:1455/auth/callback?state=original&code=fixture-code';
    el('close').click();
    assert.equal(el('callback').value,'');
    assert.equal(el('url').value,'');
    controller.open(target); await tick();
    assert.equal(el('url').value,'https://auth.example.test/login?state=original');
    assert.match(el('message').textContent,/续用.*原/);
    assert.match(el('message').textContent,/7 分 5 秒/);
    assert.ok(calls.every(([,options]) => !JSON.parse(options.body).restart));
    el('callback').value='http://localhost:1455/auth/callback?state=original&code=fixture-code';
    submit('web-form'); await tick(); await tick();
    assert.equal(state.saved,1);
    assert.equal(el('dialog').open,false);
    assert.equal(w.localStorage.length,0);
    assert.equal(w.sessionStorage.length,0);
    const prefix = privatePool ? '/api/group-gpt/a/accounts/' : '/api/accounts/gpt/';
    assert.ok(calls.every(([url]) => url.startsWith(prefix)));
  }
});

test('only the explicit new link action requests replacement of a pending authorization', async t => {
  const {controller,account,el,calls,state} = page(t);
  let pending = 'original';
  state.handler = async (_url,options) => {
    if (JSON.parse(options.body).restart === true) pending = 'replacement';
    return {ok:true,json:async () => ({auth_url:`https://auth.example.test/login?state=${pending}`,expires_in:900,resumed:false})};
  };
  controller.open(account); await tick();
  assert.equal(el('url').value,'https://auth.example.test/login?state=original');
  el('callback').value='http://localhost:1455/auth/callback?state=original&code=fixture-code';
  el('retry').click(); await tick();
  assert.deepEqual(JSON.parse(calls.at(-1)[1].body),{revision:'revision-one',restart:true});
  assert.equal(el('url').value,'https://auth.example.test/login?state=replacement');
  assert.equal(el('callback').value,'');
  assert.match(el('message').textContent,/重新获取.*作废旧链接/);
  el('close').click(); controller.open(account); await tick();
  assert.equal(JSON.parse(calls.at(-1)[1].body).restart,undefined);
  assert.equal(el('url').value,'https://auth.example.test/login?state=replacement');
});

test('closing during link loading discards the old UI response without requesting a replacement on reopen', async t => {
  const {controller,account,el,state,calls} = page(t);
  let release;
  state.handler = () => new Promise(resolve => {release=resolve;});
  controller.open(account);
  el('close').click();
  state.handler = async () => ({ok:true,json:async () => ({auth_url:'https://auth.example.test/login?state=original',resumed:true,expires_in:20})});
  controller.open(account); await tick();
  release({ok:true,json:async () => ({auth_url:'https://auth.example.test/stale-ui-response',expires_in:900})}); await tick();
  assert.equal(el('url').value,'https://auth.example.test/login?state=original');
  assert.match(el('message').textContent,/20 秒/);
  assert.ok(calls.every(([,options]) => !JSON.parse(options.body).restart));
});

test('duplicate submits share one completion request and pending saves block closing', async t => {
  const {w,controller,account,el,calls,submit,state} = page(t);
  controller.open(account); await tick();
  let release;
  state.handler = () => new Promise(resolve => {release=resolve;});
  el('callback').value='http://localhost:1455/auth/callback?state=fixture&code=fixture-code';
  submit('web-form'); submit('web-form');
  assert.equal(calls.filter(([url]) => url.endsWith('/complete')).length,1);
  assert.equal(el('close').disabled,true);
  const cancel = new w.Event('cancel',{cancelable:true}); el('dialog').dispatchEvent(cancel);
  assert.equal(cancel.defaultPrevented,true);
  release({ok:false,json:async () => ({detail:'登录账号不匹配，未覆盖原授权'})});
  await tick();
  assert.match(el('message').textContent,/未覆盖原授权/);
  assert.equal(el('dialog').open,true);
  assert.equal(el('submit').disabled,false);
  assert.equal(state.saved,0);
});

test('late link responses cannot replace a newer target and failed link loading permits file fallback', async t => {
  const {controller,account,el,state,calls} = page(t);
  let release;
  state.handler = () => new Promise(resolve => {release=resolve;});
  controller.open(account);
  state.handler = async () => ({ok:false,json:async () => ({detail:'暂时无法获取登录链接'})});
  controller.open({...account,key:'account:two',login:'second@example.test'}); await tick();
  release({ok:true,json:async () => ({auth_url:'https://auth.example.test/old'})}); await tick();
  assert.match(el('target').textContent,/second@example.test/);
  assert.equal(el('url').value,'');
  assert.match(el('message').textContent,/暂时无法/);
  assert.equal(el('upload').disabled,false);
  assert.equal(calls.length,2);
});

test('preview, empty callbacks and oversized files cannot send authorization writes', async t => {
  const {w,controller,account,el,calls,submit} = page(t);
  w.__USER_PREVIEW__=true; controller.open(account); await tick();
  assert.equal(calls.length,0);
  w.__USER_PREVIEW__=false; controller.open(account); await tick();
  submit('web-form'); await tick();
  assert.match(el('message').textContent,/粘贴完整/);
  Object.defineProperty(el('file'),'files',{value:[{size:60001,text:async () => 'unused'}]});
  submit('file-form'); await tick();
  assert.match(el('message').textContent,/60 KB/);
  assert.equal(calls.length,1);
});
