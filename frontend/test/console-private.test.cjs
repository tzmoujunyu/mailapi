const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const root = path.resolve(__dirname, '../../mailapi_shared/static');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

async function page(t, group = 'a') {
  const scope = `<form id="console-scope" data-mode="private" data-group-id="${group}" data-group-name="小组 ${group}"><select id="console-scope-select"><option value="${group}">${group}</option></select></form>`;
  const dom = new JSDOM(read('admin.html').replace('<!-- CONSOLE_SCOPE -->', scope), {url:`https://example.test/admin?group_id=${group}`, runScripts:'outside-only', pretendToBeVisual:true});
  const w = dom.window, d = w.document;
  t.after(() => w.close());
  d.querySelectorAll('[data-console-public]').forEach(element => { element.hidden = true; });
  d.querySelectorAll('[data-console-private]').forEach(element => { element.hidden = false; });
  w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  w.HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new w.Event('close')); };
  w.ResizeObserver = class { observe() {} disconnect() {} };
  w.scrollTo = () => {};
  w.confirm = () => true;
  Object.defineProperty(w, 'isSecureContext', {value:true});
  const calls = [], copied = [], timers = [];
  w.navigator.clipboard = {async writeText(text) { copied.push(text); }};
  const state = {denied:false, slow:null, items:[{key:'same-key',login:'shared<script>@example.test',revision:'rev-one',mailbox_ids:['mail-one'],
    has_gpt_password:true,has_totp_secret:true,codex:[{id:'workspace-one',workspace_id:'workspace-a',usage:{used_percent:25}}]}], mails:[{name:'mail-one',email:'test@example.test',provider:'gmail',enabled:true,authorized:true,note:'<script>note</script>'}]};
  w.fetch = async (url, options = {}) => {
    calls.push([url,options]);
    assert.ok(url.startsWith(`/api/group-gpt/${group}/`), 'private controller must use only the selected group API');
    if (state.denied) return {ok:false,status:404,json:async () => ({detail:'未找到可访问的小组'})};
    if (state.quotaError && url.endsWith('/quota')) return {ok:false,status:503,json:async () => ({detail:'fixture quota unavailable'})};
    if (url.endsWith('/accounts') && !options.method && state.slow) return state.slow;
    let data = {ok:true};
    if (url.endsWith('/accounts') && !options.method) data = {items:state.items};
    if (url.endsWith('/mailboxes') && !options.method) data = {items:state.mails};
    if (url.endsWith('/credentials/password')) data = {value:'fixture-private-password'};
    if (url.endsWith('/history')) data = {items:[{actor:'member',descriptions:['修改账号']} ]};
    return {ok:true,status:200,json:async () => data};
  };
  w.setInterval = callback => { timers.push(callback); return timers.length; };
  for (const name of ['page-performance.js','coding-plan-quota.js','account-subscription.js','account-auth-check.js','account-codex-auth.js','console-private.js']) w.eval(read(name));
  // The public controller is included in the same compiled page, but must stay inactive.
  w.eval(read('admin.html').match(/<script>([\s\S]*?)<\/script>/)[1]);
  w.eval(read('management-tabs.js'));
  await flush(); await flush();
  return {w,d,state,calls,copied,timers};
}

test('private scope reuses the existing console layout, tabs and editor without fetching public configuration', async t => {
  const {d,calls} = await page(t);
  assert.equal(d.querySelector('.topbar h1').textContent, '控制台');
  assert.ok(d.querySelector('.management-tabs'));
  assert.equal(d.querySelector('.management-tabs').style.getPropertyValue('--management-count'), '2');
  d.getElementById('mail-pool-tab').click();
  assert.equal(d.getElementById('mail-pool-panel').getAttribute('aria-hidden'), 'false');
  assert.equal(d.getElementById('account-rows').querySelectorAll('tr').length, 1);
  assert.match(d.getElementById('account-rows').innerHTML, /shared&lt;script&gt;/);
  assert.ok(!d.getElementById('account-rows').innerHTML.includes('fixture-private-password'));
  d.querySelector('[data-private-action="edit"]').click();
  assert.equal(d.getElementById('gpt-account-dialog').open, true);
  assert.equal(d.getElementById('gpt-login').value, 'shared<script>@example.test');
  assert.ok(calls.every(([url]) => !url.includes('/api/admin/') && !url.startsWith('/api/accounts')));
});

test('editing and mailbox association use the displayed revision and only current-group mailbox IDs', async t => {
  const {w,d,calls} = await page(t);
  d.querySelector('[data-private-action="edit"]').click();
  d.getElementById('gpt-login').value = 'renamed@example.test';
  d.getElementById('gpt-login').dispatchEvent(new w.Event('input'));
  d.getElementById('gpt-codex-ack').checked = true;
  d.getElementById('gpt-account-form').dispatchEvent(new w.Event('submit',{cancelable:true}));
  await flush(); await flush();
  const saved = calls.find(([url,options]) => url.endsWith('/accounts/same-key') && options.method === 'PUT');
  assert.ok(saved);
  assert.deepEqual(JSON.parse(saved[1].body), {login:'renamed@example.test',subscription_expires_on:'',revision:'rev-one'});
  d.querySelector('[data-private-action="mailboxes"]').click();
  assert.equal(d.getElementById('mailbox-dialog').open,true);
  assert.equal(d.querySelectorAll('#mailbox-options input').length,1);
  assert.equal(d.querySelector('#mailbox-options input').value,'mail-one');
  d.getElementById('mailbox-form').dispatchEvent(new w.Event('submit',{cancelable:true}));
  await flush(); await flush();
  const associations = calls.filter(([url,options]) => url.endsWith('/accounts/same-key') && options.method === 'PUT');
  assert.deepEqual(JSON.parse(associations.at(-1)[1].body), {revision:'rev-one',mailbox_ids:['mail-one']});
});

test('private account rename checks its own authorization and shows expired quotas as history', async t => {
  const {w,d,calls,state,timers} = await page(t);
  Object.assign(state.items[0].codex[0], {email: 'old@example.test', reauth_required: true,
    usage: {used_percent: 4, captured_at: 1795598092, resets_at: 1796058222}});
  timers[0](); await flush(); await flush();
  assert.match(d.getElementById('account-rows').textContent, /历史数据/);
  assert.match(d.getElementById('account-rows').textContent, /采集于/);
  d.querySelector('[data-private-action="edit"]').click();
  assert.equal(d.getElementById('gpt-codex-check').hidden, false);
  assert.match(d.getElementById('gpt-codex-identity').textContent, /old@example.test.*workspace-a/);
  assert.equal(d.getElementById('gpt-codex-confirm').hidden, true, 'existing mismatch alone does not block other edits');
  d.getElementById('gpt-login').value = 'renamed@example.test';
  d.getElementById('gpt-login').dispatchEvent(new w.Event('input'));
  const submit = () => d.getElementById('gpt-account-form').dispatchEvent(new w.Event('submit',{cancelable:true}));
  submit(); await flush();
  assert.equal(calls.some(([,options]) => options.method === 'PUT'), false);
  assert.match(d.getElementById('gpt-account-error').textContent, /核对关联/);
  assert.match(d.getElementById('gpt-codex-ack').validationMessage, /核对关联/);
  d.getElementById('gpt-codex-ack').checked = true;
  d.getElementById('gpt-codex-ack').dispatchEvent(new w.Event('change'));
  assert.equal(d.getElementById('gpt-codex-ack').validationMessage, '');
  submit(); await flush(); await flush();
  const saved = calls.find(([url,options]) => url.endsWith('/accounts/same-key') && options.method === 'PUT');
  assert.ok(saved);
  assert.equal(JSON.parse(saved[1].body).login, 'renamed@example.test');
  assert.equal(saved[0], '/api/group-gpt/a/accounts/same-key');
});

test('copying credentials reads them on demand and identical account keys in another scope use its own API', async t => {
  const a = await page(t,'a');
  const b = await page(t,'b');
  for (const view of [a,b]) {
    assert.ok(!view.calls.some(([url]) => url.includes('/credentials/')));
    view.d.querySelector('[data-private-action="password"]').click();
    await flush(); await flush();
    assert.deepEqual(view.copied,['fixture-private-password']);
    assert.ok(!view.d.getElementById('account-rows').innerHTML.includes('fixture-private-password'));
  }
  assert.ok(a.calls.some(([url]) => url === '/api/group-gpt/a/accounts/same-key/credentials/password'));
  assert.ok(b.calls.some(([url]) => url === '/api/group-gpt/b/accounts/same-key/credentials/password'));
});

test('revoked membership clears rows and an older response cannot restore private data', async t => {
  const {d,state,timers} = await page(t);
  let release;
  state.slow = new Promise(resolve => { release = resolve; });
  timers[0]();
  state.denied = true;
  timers[0]();
  await flush(); await flush();
  assert.equal(d.getElementById('add-gpt-account').disabled,true);
  assert.ok(!d.getElementById('account-rows').textContent.includes('shared'));
  release({ok:true,json:async () => ({items:state.items})});
  await flush();
  assert.ok(!d.getElementById('account-rows').textContent.includes('shared'));
});

test('mail notes and listener state use the existing editor and group-only endpoints', async t => {
  const {w,d,calls} = await page(t);
  d.querySelector('[data-private-action="mail-note"]').click();
  d.getElementById('mail-note-input').value = '组内说明';
  d.getElementById('mail-note-form').dispatchEvent(new w.Event('submit',{cancelable:true}));
  await flush(); await flush();
  assert.ok(calls.some(([url,options]) => url.endsWith('/mailboxes/mail-one') && JSON.parse(options.body || '{}').note === '组内说明'));
  d.querySelector('[data-private-action="mail-toggle"]').click();
  await flush(); await flush();
  assert.ok(calls.some(([url,options]) => url.endsWith('/mailboxes/mail-one') && JSON.parse(options.body || '{}').enabled === false));
});

test('Codex controls retain their group scope and report refresh failures inside the open dialog', async t => {
  const {d,state} = await page(t);
  d.querySelector('[data-private-action="auth-files"]').click();
  assert.equal(d.getElementById('private-auth-dialog').open,true);
  assert.equal(d.querySelector('#private-auth-records a').getAttribute('href'),'/api/group-gpt/a/accounts/same-key/codex/workspace-one/auth');
  state.quotaError = true;
  d.querySelector('[data-private-action="quota"]').click();
  await flush(); await flush();
  assert.equal(d.getElementById('private-auth-error').textContent,'fixture quota unavailable');
  assert.equal(d.getElementById('private-auth-dialog').open,true);
});
