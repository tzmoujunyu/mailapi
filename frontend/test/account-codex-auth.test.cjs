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
    return {ok:true, json:async () => url.endsWith('/start') ? {auth_url:'https://auth.example.test/login?state=fixture', target_email:'shared@example.test'} : {ok:true}};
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
