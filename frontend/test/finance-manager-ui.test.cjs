const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');

const assets = path.resolve(__dirname, '../../mailapi_shared/static');
const read = name => fs.readFileSync(path.join(assets, name), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

function page(t, html, url = '/test-features#view-finance') {
  const dom = new JSDOM(html, {url: 'http://localhost' + url, runScripts: 'outside-only'});
  const w = dom.window;
  t.after(() => w.close());
  w.scrollTo = () => {};
  w.HTMLDialogElement.prototype.showModal = function () {this.open = true;};
  w.HTMLDialogElement.prototype.close = function () {this.open = false; this.dispatchEvent(new w.Event('close'));};
  return w;
}

for (const role of ['user', 'finance_manager', 'manager', 'admin']) {
  test(`${role} gets the correct finance and API capabilities on workspace startup`, async t => {
    const w = page(t, read('test-features.html'));
    const el = id => w.document.getElementById(id);
    const financeAdmin = role !== 'user', apiAdmin = ['manager', 'admin'].includes(role);
    const own = {id:'own', username:'current', project:'Own request', amount:'10.00', amount_cents:1000, status:'pending', version:1, created_at:new Date().toISOString(), files:[]};
    const others = ['one', 'two'].map(id => ({...own, id, username:id, project:'Other request ' + id}));
    const fixtures = {
      '/api/test-features/status': {role, username:'current'},
      '/api/api2api/keys': {items:[{id:'own-key', name:'My key', enabled:true}]},
      '/api/api2api/usage': {requests:0, prompt_tokens:0, completion_tokens:0, total_tokens:0, items:[]},
      '/api/api2api/engine': {engine:'legacy', models:[]},
      '/api/finance/applications': {items:[own]},
      '/api/finance/announcements': {items:[]},
      '/api/finance/groups': {items:[]},
      '/api/admin/finance/applications': {items:[own, ...others]},
      '/api/admin/finance/history': {items:[]},
      '/api/admin/finance/payers': {items:[{id:'other', username:'other', groups:[]}]},
    };
    const calls = [], invoiceRoles = [];
    w.FinanceInvoices = {start: value => invoiceRoles.push(value), summary: () => '', fill: () => {}};
    w.fetch = async (url, options = {}) => {
      calls.push([url, options]);
      return {ok:true, json:async () => fixtures[url] || {items:[]}};
    };
    w.eval(['test-finance.js', 'test-api-models.js', 'test-api-records.js', 'test-api.js', 'test-features.js'].map(read).join('\n'));
    await tick();
    assert.equal(el('finance-tabs').classList.contains('hidden'), !financeAdmin);
    assert.equal(el('fin-new-notice').classList.contains('hidden'), !financeAdmin);
    assert.equal(el('dashboard-review-link').classList.contains('hidden'), !financeAdmin);
    assert.equal(el('dashboard-pending').textContent, '1');
    assert.deepEqual(invoiceRoles, [financeAdmin]);
    assert.equal(el('api-admin-tab').hidden, !apiAdmin);
    assert.equal(el('api-audit-tab').hidden, !apiAdmin);
    assert.equal(calls.some(([url]) => url === '/api/admin/finance/applications'), financeAdmin);
    assert.equal(calls.some(([url]) => url.startsWith('/api/admin/api2api/')), false);
    if (financeAdmin) {
      assert.equal(el('dashboard-review').textContent, '3');
      assert.equal(el('admin-finance-rows').querySelectorAll('[data-review][data-result="approved"]').length, 3, el('finance-status').textContent);
      el('finance-open-form').click();
      el('fin-apply-other').click();el('fin-apply-invoice').click();
      await tick();
      assert.equal(el('fin-payer-picker').hidden, false);
      assert.equal(calls.some(([url]) => url === '/api/admin/finance/payers'), true);
    }
    if (!apiAdmin) {
      el('api-admin-tab').click();
      el('api-audit-tab').click();
      assert.equal(w.document.querySelector('[data-api-panel="settings"]').hidden, true);
      assert.equal(w.document.querySelector('[data-api-panel="audit"]').hidden, true);
      assert.equal(calls.some(([url]) => url.startsWith('/api/admin/api2api/')), false);
    }
    w.document.dispatchEvent(new w.CustomEvent('test:view-enter'));
    await tick();
    assert.equal(calls.some(([url]) => url.startsWith('/api/admin/api2api/')), false);
    w.location.hash='#view-api2api';
    w.dispatchEvent(new w.HashChangeEvent('hashchange'));
    await tick();await tick();
    assert.equal(el('api-key-list').textContent.includes('My key'), true);
    if(apiAdmin){el('api-admin-tab').click();await tick();assert.equal(calls.some(([url])=>url.startsWith('/api/admin/api2api/')),true);}
  });
}

for (const role of ['admin', 'manager']) {
  test(`${role} can create a finance manager while existing role-edit permissions stay intact`, async t => {
    const w = page(t, read('access.html'), '/admin/access');
    const el = id => w.document.getElementById(id), calls = [];
    const fixtures = {
      '/api/auth/me': {user:{id:role, username:role, role}},
      '/api/admin/users': {items:[{id:'finance', username:'finance', role:'finance_manager'}]},
      '/api/admin/groups': {items:[]},
      '/api/admin/resources': {items:[]},
    };
    w.fetch = async (url, options = {}) => {calls.push([url, options]); return {ok:true, json:async () => fixtures[url] || {}};};
    w.eval(read('access.js'));
    await tick();
    assert.match(el('users').textContent, /财务管理员/);
    assert.equal(Boolean(el('users').querySelector('[data-edit-user="finance"]')), role === 'admin');
    el('add-user').click();
    el('username').value = 'finance-new';
    el('user-role').value = 'finance_manager';
    el('user-password').value = 'fixture-only-password';
    el('user-form').dispatchEvent(new w.Event('submit', {cancelable:true}));
    await tick();
    assert.equal(JSON.parse(calls.find(([url, options]) => url === '/api/admin/users' && options.method === 'POST')[1].body).role, 'finance_manager');
    if (role === 'admin') {
      el('users').querySelector('[data-edit-user="finance"]').click();
      assert.equal(el('user-role').value, 'finance_manager');
      assert.equal(el('user-role').disabled, false);
      el('user-dialog').close();
      el('batch-users').click();
      el('batch-usernames').value = 'finance-one\nfinance-two';
      el('batch-user-role').value = 'finance_manager';
      el('batch-user-password').value = 'fixture-only-password';
      el('batch-user-form').dispatchEvent(new w.Event('submit', {cancelable:true}));
      await tick();
      assert.equal(JSON.parse(calls.find(([url]) => url === '/api/admin/users/batch')[1].body).role, 'finance_manager');
    } else assert.equal(el('batch-users').hidden, true);
  });
}

test('the finance role is translated and never gains account management through the session menu', async t => {
  const w = page(t, '<body></body>', '/');
  w.eval(read('test-i18n-en.js'));
  w.SiteLanguage = {t: value => w.MILVLG_EN[value] || value};
  w.fetch = async () => ({ok:true, json:async () => ({user:{username:'finance', role:'finance_manager'}, groups:[]})});
  w.eval(read('session.js'));
  await tick();
  const identity = w.document.querySelector('[data-identity]'), management = w.document.querySelector('[data-management]');
  assert.equal(identity.textContent, 'finance · Finance manager');
  assert.equal(management.hidden, true);
  for (const role of ['manager', 'finance_manager', 'user', 'admin']) {
    w.dispatchEvent(new w.CustomEvent('test:session', {detail:{user:{username:role, role}, groups:[]}}));
    assert.equal(management.hidden, !['manager', 'admin'].includes(role));
  }
  assert.ok(w.MILVLG_EN['角色只能是用户、普通管理员或财务管理员']);
  assert.ok(w.MILVLG_EN['admin 为唯一保留账户，新增角色只能是用户、普通管理员或财务管理员']);
});

test('finance managers retain the ordinary permission-filtered resource workspace', async t => {
  const w = page(t, read('test-features.html'));
  const calls = [], fixtures = {
    '/api/auth/me': {user:{role:'finance_manager'}},
    '/api/accounts?include_groups=1': {items:[]},
    '/api/coding-plans': {items:[{id:'allowed', name:'Assigned plan', provider:'coding'}]},
    '/api/relay-accounts': {items:[]},
  };
  w.fetch = async url => {calls.push(url); return {ok:true, json:async () => fixtures[url]};};
  w.eval(read('account-subscription.js'));
  w.eval(read('test-workspace.js'));
  await tick();
  assert.equal(w.document.getElementById('workspace-asset-count').textContent, '1');
  assert.notEqual(w.document.getElementById('workspace-resource-link').getAttribute('href'), '/admin');
  assert.match(w.document.getElementById('workspace-plans-items').textContent, /Assigned plan/);
  assert.equal(calls.some(url => url.startsWith('/api/admin/')), false);
});
