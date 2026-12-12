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
  w.HTMLDialogElement.prototype.close = function() { this.open = false; this.dispatchEvent(new w.Event('close')); };
  const users = Array.from({length:54}, (_, i) => ({id:`u${i}`, username:`user${i}`, role:i % 2 ? 'user' : 'finance_manager', note:i === 52 ? '<img src=x onerror=alert(1)> 特别备注' : '', must_change_password:i === 1}));
  const groups = [{id:'a', name:'Agent-1', member_ids:['u1','u52'], resource_keys:[]}];
  const requests = [];
  w.fetch = async (url, options={}) => {
    requests.push([url, options]);
    return {ok:true, json:async() => url === '/api/auth/me' ? {user:{id:'root',username:'root',role}} : {items:url === '/api/admin/users' ? users : url === '/api/admin/groups' ? groups : []}};
  };
  w.eval(read('account-subscription.js'));
  w.eval(read('item-interactions.js'));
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

test('admin sees profile completeness and opens a masked read-only detail sheet by clicking the row', async t => {
  const {w,d,users,requests,change} = await page(t);
  users[1].profile_summary = {has_student_number:true,has_bank_card:true,has_bank_name:true,student_number_masked:'00***45',bank_card_masked:'•••• 0123',bank_name_masked:'测试银行…',updated_at:'2026-12-10T01:00:00Z'};
  users[1].security_summary = {totp_enabled:true,passkey_count:2,recovery_configured:true};
  users[1].last_login_at='2026-12-10T03:00:00Z';users[1].created_at='2026-11-01T00:00:00Z';
  users[2].profile_summary = {has_student_number:true,has_bank_card:false,has_bank_name:false};
  users[3].profile_summary = {};
  w.dispatchEvent(new w.Event('focus'));await tick();
  assert.equal(d.getElementById('accounts-profile').hidden,false);
  change('accounts-profile','complete');
  assert.equal(d.getElementById('users').rows.length,1);
  assert.match(d.getElementById('users').textContent,/资料齐全/);
  const before = requests.length;
  d.getElementById('users').rows[0].cells[0].click();
  const sheet = d.getElementById('account-summary-dialog');
  assert.equal(sheet.open,true);
  const content = d.getElementById('account-summary-content');
  assert.match(content.textContent,/00\*\*\*45/);assert.match(content.textContent,/•••• 0123/);
  assert.match(content.textContent,/2 个/);assert.match(content.textContent,/已绑定/);
  assert.equal(content.querySelector('input'),null);
  assert.equal(requests.length,before,'opening details does not request full financial information');
  d.getElementById('account-summary-edit').click();
  assert.equal(sheet.open,false);
  assert.equal(content.textContent,'');
  assert.equal(d.getElementById('user-dialog').open,true);
  assert.equal(d.getElementById('username').value,'user1');
});

test('admin can filter missing profiles, sort login time, and search the masked card suffix', async t => {
  const {w,d,users,change} = await page(t);
  users[1].profile_summary = {has_student_number:true,has_bank_card:false,has_bank_name:false};
  users[2].profile_summary = {};
  users[52].profile_summary = {has_student_number:true,has_bank_card:true,has_bank_name:true,bank_card_masked:'•••• 9876'};
  users[52].last_login_at='2026-12-10T12:00:00Z';
  w.dispatchEvent(new w.Event('focus'));await tick();
  change('accounts-profile','partial');assert.equal(d.getElementById('users').rows.length,1);
  assert.match(d.getElementById('users').textContent,/user1/);
  change('accounts-profile','empty');assert.equal(d.getElementById('users').rows.length,1);
  assert.match(d.getElementById('users').textContent,/user2/);
  d.getElementById('accounts-reset').click();change('accounts-search','9876');
  assert.equal(d.getElementById('users').rows.length,1);assert.match(d.getElementById('users').textContent,/user52/);
  d.getElementById('accounts-reset').click();
  const sort=d.querySelector('[data-account-sort="last_login_at"]');sort.click();sort.click();
  assert.match(d.getElementById('users').rows[0].textContent,/user52/);
  assert.equal(d.getElementById('users-table').hasAttribute('data-hide-created'),true);
  const input=d.querySelector('[data-account-column="created"]');input.checked=true;input.dispatchEvent(new w.Event('change'));
  assert.equal(d.getElementById('users-table').hasAttribute('data-hide-created'),false);
});

test('ordinary managers never receive an account detail entry even when an unexpected summary is supplied', async t => {
  const {w,d,users,change} = await page(t,'manager');
  users[1].profile_summary={has_bank_card:true,bank_card_masked:'•••• 9876'};
  w.dispatchEvent(new w.Event('focus'));await tick();
  change('accounts-search','user1');
  assert.equal(d.getElementById('accounts-profile').hidden,true);
  assert.equal(d.querySelector('[data-account-details]'),null);
  assert.doesNotMatch(d.getElementById('users').textContent,/9876/);
  assert.ok([...d.querySelectorAll('[data-account-admin-column]')].every(label=>label.hidden));
});

test('account detail actions preserve deletion confirmation, reserved accounts and read-only preview', async t => {
  const {w,d,users,requests,change} = await page(t);
  users[0].role='admin';
  w.dispatchEvent(new w.Event('focus'));await tick();
  change('accounts-search','user0');d.querySelector('[data-account-details="u0"]').click();
  const sheet=d.getElementById('account-summary-dialog'), remove=d.getElementById('account-summary-delete');
  assert.equal(remove.hidden,true);
  sheet.close();change('accounts-search','user1');d.querySelector('[data-account-details="u1"]').click();
  w.confirm=()=>false;remove.click();await tick();
  assert.equal(requests.some(([,options])=>options.method==='DELETE'),false);
  assert.equal(sheet.open,true);
  const fetch=w.fetch;
  w.fetch=(url,options={})=>{
    if(options.method==='DELETE')users.splice(users.findIndex(user=>user.id==='u1'),1);
    return fetch(url,options);
  };
  w.confirm=()=>true;remove.click();await tick();
  assert.equal(requests.filter(([url,options])=>url==='/api/admin/users/u1'&&options.method==='DELETE').length,1);
  assert.equal(sheet.open,false);
  change('accounts-search','user52');d.querySelector('[data-account-details="u52"]').click();
  assert.equal(d.getElementById('account-summary-content').querySelector('img'),null);
  sheet.close();w.SitePreview={readOnly:true};d.querySelector('[data-account-details="u52"]').click();
  assert.equal(d.getElementById('account-summary-edit').disabled,true);
  assert.equal(d.getElementById('account-summary-preview').hidden,true);
  assert.equal(remove.hidden,true);
});
