const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const flush = () => new Promise(resolve => setImmediate(resolve));

function page() {
  const nodes = new Map(), calls = [], documentEvents = {}, copies = [];
  const account = group => ({key:`account-${group}`, login:`${group}<script>@example.com`, revision:`revision-${group}`,
    mailbox_ids:[], has_gpt_password:true, has_totp_secret:true, codex:[]});
  const state = {groups:[{id:'a',name:'A组'},{id:'b',name:'B组'}], accounts:{a:[account('a')], b:[account('b')]},
    mails:{a:[{name:'mail-a',email:'a@example.com',provider:'gmail',note:'<script>note</script>',enabled:true,authorized:true}],b:[]}, responses:new Map()};
  function node(id) {
    if (!nodes.has(id)) nodes.set(id, {id, value:'', innerHTML:'', textContent:'', disabled:false, hidden:false, dataset:{}, listeners:{}, classList:{toggle(){}},
      reset() {}, querySelectorAll() { return []; }, removeAttribute(name) { delete this[name]; },
      setAttribute(name,value) { this[name] = value; },
      addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); },
      showModal() { this.open = true; }, close() { this.open = false; for (const handler of this.listeners.close || []) handler(); },
    });
    return nodes.get(id);
  }
  const dialogs = ['group-account-dialog','group-auth-dialog','group-mail-auth-dialog','group-mail-edit-dialog','group-history-dialog'].map(node);
  const document = {hidden:false, getElementById:node,
    querySelector(selector) { return selector === 'dialog[open]' ? dialogs.find(dialog => dialog.open) : null; },
    querySelectorAll(selector) { return selector === 'dialog' ? dialogs : []; },
    createElement() { return {click() {}}; },
    addEventListener(type, handler) { (documentEvents[type] ||= []).push(handler); },
  };
  const fetch = async (url, options = {}) => {
    calls.push([url, options]);
    if (state.responses.has(url)) return state.responses.get(url)(options);
    const path = url.split('?')[0], parts = path.split('/');
    let value;
    if (path === '/api/group-gpt/groups') value = {items:state.groups};
    else if (parts.at(-1) === 'accounts') value = options.method === 'POST' ? {item:account(parts[3])} : {items:state.accounts[parts[3]] || []};
    else if (parts.at(-1) === 'mailboxes') value = {items:state.mails[parts[3]] || []};
    else if (parts.at(-1) === 'password') value = {value:'private-fixture-password'};
    else if (parts.at(-1) === 'totp-code') value = {value:'123456',expires_at:Date.now()/1000+20};
    else value = {ok:true};
    return {ok:true, json:async () => value};
  };
  const context = vm.createContext({document, fetch, location:{search:''}, URLSearchParams, URL, Blob, Date, Promise,
    navigator:{clipboard:{async writeText(value) { copies.push(value); }}}, confirm:() => true,
    setInterval(callback) { state.poll = callback; }, setTimeout, console});
  vm.runInContext(fs.readFileSync('mailapi_shared/static/group-console.js','utf8'),context);
  const event = {preventDefault(){}};
  async function emit(id,type) { for (const handler of node(id).listeners[type] || []) handler(event); await flush(); }
  async function click(action,key) {
    const button = {dataset:{action,key}};
    for (const handler of documentEvents.click || []) handler({target:{closest:selector => selector === '[data-action]' ? button : null}});
    await flush();
  }
  return {node,nodes,state,calls,copies,emit,click};
}

test('group console loads one selected group and escapes shared labels', async () => {
  const app = page(); await flush();
  assert.equal(app.node('group-select').value,'a');
  assert.match(app.node('group-gpt-rows').innerHTML,/a&lt;script&gt;/);
  assert.doesNotMatch(app.node('group-gpt-rows').innerHTML,/b&lt;script&gt;/);
  assert.match(app.node('group-mail-rows').innerHTML,/&lt;script&gt;note/);
  assert.ok(app.calls.some(([url]) => url === '/api/group-gpt/a/accounts'));
  assert.ok(!app.calls.some(([url]) => url.includes('/api/admin/')));
});

test('switching groups clears the old rows before a slow response and ignores a late result', async () => {
  const app = page(); await flush();
  let respond;
  app.state.responses.set('/api/group-gpt/b/accounts', () => new Promise(resolve => {respond = resolve;}));
  app.node('group-select').value = 'b';
  await app.emit('group-select','change');
  assert.doesNotMatch(app.node('group-gpt-rows').innerHTML,/a&lt;script&gt;/);
  respond({ok:true,json:async () => ({items:app.state.accounts.b})}); await flush();
  assert.match(app.node('group-gpt-rows').innerHTML,/b&lt;script&gt;/);
  assert.doesNotMatch(app.node('group-gpt-rows').innerHTML,/a&lt;script&gt;/);
});

test('secret copying makes a fresh request scoped to the selected group', async () => {
  const app = page(); await flush();
  await app.click('password','account-a');
  assert.deepEqual(app.copies,['private-fixture-password']);
  assert.ok(app.calls.some(([url]) => url === '/api/group-gpt/a/accounts/account-a/credentials/password'));
  assert.doesNotMatch(app.node('group-gpt-rows').innerHTML,/private-fixture-password/);
});

test('editing sends the account revision, keeps empty secrets and cannot submit another group', async () => {
  const app = page(); await flush();
  await app.click('edit','account-a');
  app.node('group-account-login').value = 'renamed@example.com';
  await app.emit('group-account-form','submit');
  const call = app.calls.find(([url,options]) => url === '/api/group-gpt/a/accounts/account-a' && options.method === 'PUT');
  assert.ok(call);
  const body = JSON.parse(call[1].body);
  assert.equal(body.revision,'revision-a');
  assert.equal(body.login,'renamed@example.com');
  assert.ok(!('password' in body));
  assert.ok(!('secret' in body));
  assert.ok(!('owner_group_id' in body));
});

test('revoked group access clears cached account rows and mail codes', async () => {
  const app = page(); await flush();
  app.state.groups = [];
  app.state.responses.set('/api/group-gpt/a/accounts', () => ({ok:false,status:404,json:async () => ({detail:'未找到可访问的小组'})}));
  await app.emit('group-refresh','click');
  assert.doesNotMatch(app.node('group-gpt-rows').innerHTML,/a&lt;script&gt;/);
  assert.doesNotMatch(app.node('group-mail-rows').innerHTML,/a@example.com/);
  assert.equal(app.node('group-add-gpt').disabled,true);
});

test('the group console exposes private Gmail and Outlook setup alongside GPT management', () => {
  const html = fs.readFileSync('mailapi_shared/static/group-console.html','utf8');
  for (const id of ['group-select','group-add-gpt','group-add-gmail','group-add-outlook','group-account-mailboxes','group-mail-callback-form']) {
    assert.ok(html.includes(`id="${id}"`));
  }
  assert.match(html,/仅在所属小组内共享/);
});
