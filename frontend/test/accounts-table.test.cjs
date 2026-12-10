const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const root = path.resolve(__dirname, '../../mailapi_shared/static');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

async function page(t, role = 'admin') {
  const dom = new JSDOM(read('access.html'), {url:'http://localhost/access', runScripts:'outside-only'});
  const w = dom.window, d = w.document;
  t.after(() => w.close());
  w.HTMLDialogElement.prototype.showModal = function() { this.open = true; };
  w.HTMLDialogElement.prototype.close = function() { this.open = false; };
  const users = Array.from({length:54}, (_, i) => ({id:`u${i}`, username:`user${i}`, role:i % 2 ? 'user' : 'finance_manager', note:i === 52 ? '<img src=x onerror=alert(1)> 特别备注' : '', must_change_password:i === 1}));
  const groups = [{id:'a', name:'Agent-1', member_ids:['u1','u52'], resource_keys:[]}];
  const requests = [];
  w.fetch = async (url, options={}) => {
    requests.push([url, options]);
    return {ok:true, json:async() => url === '/api/auth/me' ? {user:{id:'root',username:'root',role}} : {items:url === '/api/admin/users' ? users : url === '/api/admin/groups' ? groups : []}};
  };
  w.eval(read('account-subscription.js'));
  w.eval(read('access.js'));
  await tick();
  const change = (id, value) => { d.getElementById(id).value = value; d.getElementById(id).dispatchEvent(new w.Event(id === 'accounts-search' ? 'input' : 'change')); };
  return {w,d,users,requests,change};
}

test('account table filters the complete data set before paging and escapes account notes', async t => {
  const {d,change} = await page(t);
  assert.equal(d.getElementById('users').rows.length,25);
  assert.equal(d.getElementById('accounts-count').textContent,'1–25 / 54 个账户');
  change('accounts-search','特别备注');
  assert.equal(d.getElementById('users').rows.length,1);
  assert.match(d.getElementById('users').textContent,/user52/);
  assert.equal(d.getElementById('users').querySelector('img'),null);
  change('accounts-role','user');
  assert.match(d.getElementById('users').textContent,/没有匹配/);
  d.getElementById('accounts-reset').click();
  change('accounts-group','a');
  assert.equal(d.getElementById('users').rows.length,2);
  assert.match(d.getElementById('users').textContent,/待修改初始密码/);
  change('accounts-group','ungrouped');
  assert.equal(d.getElementById('accounts-count').textContent,'1–25 / 52 个账户');
});

test('account sorting, page size, column visibility and page clamping preserve the records', async t => {
  const {d,w,users,change} = await page(t);
  const sort = d.querySelector('[data-account-sort="username"]');
  sort.click();
  assert.equal(sort.closest('th').getAttribute('aria-sort'),'ascending');
  assert.match(d.getElementById('users').rows[0].textContent,/user0/);
  sort.click();
  assert.equal(sort.closest('th').getAttribute('aria-sort'),'descending');
  assert.match(d.getElementById('users').rows[0].textContent,/user53/);
  change('accounts-size','10');
  assert.equal(d.getElementById('users').rows.length,10);
  d.getElementById('accounts-next').click();
  assert.equal(d.getElementById('accounts-count').textContent,'11–20 / 54 个账户');
  const column = d.querySelector('[data-account-column="group"]');
  column.checked = false; column.dispatchEvent(new w.Event('change'));
  assert.equal(d.getElementById('users-table').hasAttribute('data-hide-group'),true);
  users.splice(4);
  w.dispatchEvent(new w.Event('focus')); await tick();
  assert.equal(d.getElementById('accounts-page').textContent,'1 / 1');
  assert.equal(d.getElementById('users').rows.length,4);
  assert.equal(d.getElementById('accounts-next').disabled,true);
});

test('page-wide search reaches accounts outside the current page without hiding the pager results', async t => {
  const {w,d} = await page(t);
  w.eval(read('management-search.js'));
  const search = d.getElementById('management-search');
  search.value='user52'; search.dispatchEvent(new w.Event('input'));
  await new Promise(resolve=>setTimeout(resolve,240));
  assert.equal(d.getElementById('users').rows.length,1);
  assert.match(d.getElementById('users').textContent,/user52/);
  assert.equal(d.getElementById('users').rows[0].hidden,false);
  assert.equal(d.getElementById('accounts-count').textContent,'1–1 / 1 个账户');
  assert.match(d.getElementById('management-search-results').textContent,/账户管理 · 1/);
});

test('ordinary managers retain their restricted account actions after table filtering', async t => {
  const {d,change,requests} = await page(t,'manager');
  change('accounts-search','user52');
  assert.equal(d.getElementById('users').querySelector('[data-edit-user]'),null);
  assert.equal(d.getElementById('users').querySelector('[data-delete-user]'),null);
  change('accounts-search','user1');
  assert.ok(d.getElementById('users').querySelector('[data-edit-user="u1"]'));
  assert.equal(requests.some(([, options]) => options.method),false);
});
