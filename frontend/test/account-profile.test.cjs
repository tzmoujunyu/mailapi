const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const read = name => fs.readFileSync(path.join(process.env.MAILAPI_PROFILE_UI_ROOT || path.join(__dirname, '../../mailapi_shared/static'), name), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));
const cardNumber = '6222021234567890123';

async function setup(t, {finance = {}, readOnly = false, fetcher, confirmPassword = async () => 'fixture-current-password'} = {}) {
  const dom = new JSDOM(read('account-profile.html'), {url:'http://localhost/account', runScripts:'outside-only'});
  const w = dom.window, d = w.document, calls = [], startup = [];
  t.after(() => w.close());
  w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  w.HTMLDialogElement.prototype.close = function (value = '') { this.open = false; this.returnValue = value; this.dispatchEvent(new w.Event('close')); };
  let current = {student_number:'0012345', bank_name:'测试银行支行', has_bank_card:true, bank_card_masked:'•••• 0123', revision:1, editable:true, ...finance};
  w.WorkspacePage = {waitUntil: promise => startup.push(promise)};
  w.SiteSecurity = {confirmPassword};
  w.fetch = async (url, options = {}) => {
    calls.push([url, options]);
    if (fetcher) return fetcher(url, options);
    let result;
    if (options.method === 'PUT') {
      const data = JSON.parse(options.body);
      current = {...current, student_number:data.student_number, bank_name:data.bank_name, revision:current.revision + 1, updated_at:new Date().toISOString()};
      if ('bank_card_number' in data) current.has_bank_card = Boolean(data.bank_card_number);
      result = {finance:current};
    } else if (url.endsWith('/bank-card')) result = {bank_card_number:cardNumber};
    else result = {user:{username:'alice', role:'user'}, groups:[{name:'A组'}], finance:readOnly ? {hidden:true, editable:false} : current, read_only:readOnly};
    return {ok:true, json:async () => result};
  };
  w.eval(read('account-profile.js'));
  await Promise.all(startup);
  const set = (id, value) => { if(d.getElementById('account-finance-form').hidden)d.getElementById('profile-edit').click(); d.getElementById(id).value = value; d.getElementById(id).dispatchEvent(new w.Event('input')); };
  const submit = () => d.getElementById('account-finance-form').dispatchEvent(new w.Event('submit', {cancelable:true}));
  return {w, d, calls, set, submit, el:id => d.getElementById(id)};
}

test('personal information loads before page readiness and the card stays absent until explicitly revealed', async t => {
  const {w,el,calls} = await setup(t);
  assert.equal(el('profile-username').textContent, 'alice');
  assert.equal(el('profile-groups').textContent, 'A组');
  assert.equal(el('profile-student').value, '0012345');
  assert.equal(el('profile-card').value, '');
  assert.equal(el('profile-card').type, 'text');
  assert.equal(el('account-finance-form').hidden, true);
  assert.equal(el('profile-card-view').textContent, '•••• 0123');
  assert.equal(el('profile-card-hint').textContent, '•••• 0123');
  assert.equal(el('profile-save').disabled, true);
  assert.equal(calls.length, 1);
  el('profile-card-reveal').click(); await tick();
  const revealCall = calls.find(([url]) => url.endsWith('/bank-card'));
  assert.equal(revealCall[1].method, 'POST');
  assert.equal(JSON.parse(revealCall[1].body).current_password, 'fixture-current-password');
  assert.equal(el('profile-card').value, '');
  assert.equal(el('profile-card-view').textContent, cardNumber);
  assert.equal(el('profile-card').type, 'text');
  assert.equal(el('profile-card-reveal').getAttribute('aria-label'), '隐藏银行卡号');
  assert.equal(el('profile-save').disabled, true);
  el('profile-card-reveal').click();
  assert.equal(el('profile-card').value, '');
  assert.equal(el('profile-card-view').textContent, '•••• 0123');
  el('profile-card-reveal').click(); await tick();
  w.dispatchEvent(new w.Event('pagehide'));
  assert.equal(el('profile-card').value, '');
  assert.equal(el('profile-card-view').textContent, '•••• 0123');
});

test('login autofill cannot replace saved financial display or submit from view mode', async t => {
  const {w,el,calls,submit} = await setup(t);
  el('profile-student').value = 'alice';
  el('profile-card').value = 'fixture-website-password';
  for(const id of ['profile-student','profile-card'])el(id).dispatchEvent(new w.Event('input'));
  assert.equal(el('profile-student-view').textContent,'0012345');
  assert.equal(el('profile-card-view').textContent,'•••• 0123');
  assert.equal(el('profile-save').disabled,true);
  submit(); await tick();
  assert.equal(calls.some(([,options]) => options.method === 'PUT'),false);
  el('profile-edit').click();
  assert.equal(el('profile-student').value,'0012345');
  assert.equal(el('profile-card').value,'');
  assert.equal(el('profile-fields').disabled,false);
  el('profile-reset').click();
  assert.equal(el('account-finance-form').hidden,true);
});

test('invalid credential-like card input is rejected before identity confirmation or saving', async t => {
  let confirmations = 0;
  const {el,set,submit,calls} = await setup(t,{confirmPassword:async () => {confirmations++;return 'fixture-current-password';}});
  set('profile-card','fixture-website-password'); submit(); await tick();
  assert.match(el('profile-status').textContent,/12–30 位数字/);
  assert.equal(confirmations,0);
  assert.equal(calls.some(([,options]) => options.method === 'PUT'),false);
  set('profile-card',cardNumber); submit(); await tick();
  assert.equal(confirmations,1);
  assert.equal(JSON.parse(calls.find(([,options]) => options.method === 'PUT')[1].body).bank_card_number,cardNumber);
  assert.equal(el('account-finance-form').hidden,true);
});

test('password confirmation cannot change the captured profile payload and saved view never echoes autofill', async t => {
  let app;
  app = await setup(t,{confirmPassword:async () => {
    app.el('profile-student').value = 'alice';app.el('profile-card').value = 'fixture-website-password';
    return 'fixture-current-password';
  }});
  app.set('profile-student','202612345'); app.submit(); await tick();
  const payload = JSON.parse(app.calls.find(([,options]) => options.method === 'PUT')[1].body);
  assert.equal(payload.student_number,'202612345');
  assert.ok(!('bank_card_number' in payload));
  assert.equal(app.el('profile-student-view').textContent,'202612345');
  assert.equal(app.el('profile-card').value,'');
  assert.equal(app.el('profile-card-view').textContent,'•••• 0123');
});

test('erasing an unsubmitted replacement leaves the saved card untouched until explicitly cleared', async t => {
  const {set,submit,calls} = await setup(t);
  set('profile-card',cardNumber);set('profile-card','');set('profile-bank','修改支行');
  submit();await tick();
  const payload = JSON.parse(calls.find(([,options]) => options.method === 'PUT')[1].body);
  assert.ok(!('bank_card_number' in payload));
});

test('editing other fields omits the unchanged card while clear is an explicit saved operation', async t => {
  const {set,submit,calls,el} = await setup(t);
  set('profile-bank', '新支行'); submit(); await tick();
  let payload = JSON.parse(calls.find(([,options]) => options.method === 'PUT')[1].body);
  assert.equal(payload.bank_name, '新支行');
  assert.equal(payload.student_number, '0012345');
  assert.equal(payload.current_password, 'fixture-current-password');
  assert.ok(!('bank_card_number' in payload));
  assert.equal(el('profile-status').textContent, '已保存');
  el('profile-edit').click();
  el('profile-card-clear').click();
  assert.match(el('profile-card-hint').textContent, /保存后/);
  submit(); await tick();
  payload = JSON.parse(calls.filter(([,options]) => options.method === 'PUT').at(-1)[1].body);
  assert.equal(payload.bank_card_number, '');
});

test('each save asks for a fresh password and cancelling preserves unsaved changes without a request', async t => {
  let confirmations = 0, accept = false;
  const {set,submit,calls,el} = await setup(t, {confirmPassword:async () => { confirmations++; return accept ? 'fixture-password' : null; }});
  set('profile-bank', '修改的支行'); submit(); await tick();
  assert.equal(confirmations, 1);
  assert.equal(calls.filter(([,options]) => options.method === 'PUT').length, 0);
  assert.equal(el('profile-bank').value, '修改的支行');
  assert.equal(el('profile-save').disabled, false);
  accept = true; submit(); await tick();
  set('profile-bank', '再次修改'); submit(); await tick();
  assert.equal(confirmations, 3);
  assert.equal(calls.filter(([,options]) => options.method === 'PUT').length, 2);
});

test('cancelled reveal does not fetch or display the stored card', async t => {
  const {el,calls} = await setup(t, {confirmPassword:async () => null});
  el('profile-card-reveal').click(); await tick();
  assert.equal(calls.filter(([url]) => url.endsWith('/bank-card')).length, 0);
  assert.equal(el('profile-card').value, '');
  assert.equal(el('profile-card').type, 'text');
});

test('new cards use an explicit payment field and save only once during a slow request', async t => {
  let finish;
  const initial = {student_number:'', bank_name:'', revision:0, editable:true};
  const {set,submit,el,calls,w} = await setup(t, {fetcher:async (url, options) => {
    if (options.method === 'PUT') return new Promise(resolve => { finish = () => resolve({ok:true,json:async()=>({finance:{...initial,has_bank_card:true,revision:1}})}); });
    return {ok:true,json:async()=>({user:{username:'alice',role:'user'},groups:[],finance:initial})};
  }});
  set('profile-card', cardNumber); submit(); submit(); await tick();
  assert.equal(el('profile-card').type, 'text');
  assert.equal(el('profile-card').autocomplete, 'section-finance billing cc-number');
  assert.equal(calls.filter(([,o]) => o.method === 'PUT').length, 1);
  assert.equal(JSON.parse(calls.at(-1)[1].body).bank_card_number, cardNumber);
  assert.equal(el('profile-fields').disabled, true);
  assert.equal(await w.AccountProfile.canLeave(), false);
  finish(); await tick();
  assert.equal(el('profile-card').value, '');
  assert.equal(el('profile-save').disabled, true);
});

test('discarding edits is confirmed and choosing to stay preserves the form', async t => {
  const {w,set,el} = await setup(t);
  set('profile-student', 'new-number');
  let decision = w.AccountProfile.canLeave();
  assert.equal(el('profile-leave-dialog').open, true);
  el('profile-keep-editing').click();
  assert.equal(await decision, false);
  assert.equal(el('profile-student').value, 'new-number');
  const unload = new w.Event('beforeunload', {cancelable:true});
  w.dispatchEvent(unload); assert.equal(unload.defaultPrevented, true);
  decision = w.AccountProfile.canLeave(); el('profile-discard').click();
  assert.equal(await decision, true);
  assert.equal(el('profile-student').value, '0012345');
  assert.equal(el('profile-save').disabled, true);
});

test('late card reveal cannot overwrite typing or reveal data after leaving the page', async t => {
  let finish;
  const {w,set,el} = await setup(t, {fetcher:async url => {
    if (url.endsWith('/bank-card')) return new Promise(resolve => { finish = () => resolve({ok:true,json:async()=>({bank_card_number:cardNumber})}); });
    return {ok:true,json:async()=>({user:{username:'alice',role:'user'},groups:[],finance:{student_number:'',bank_name:'',revision:1,editable:true,has_bank_card:true}})};
  }});
  el('profile-card-reveal').click(); await tick();
  assert.equal(await w.AccountProfile.canLeave(), true);
  finish(); await tick();
  assert.equal(el('profile-card').value, '');
  assert.equal(el('profile-card').type, 'text');
  el('profile-card-reveal').click(); await tick(); set('profile-card', '123456789012');
  finish(); await tick();
  assert.equal(el('profile-card').value, '123456789012');
  assert.equal(el('profile-card').type, 'text');
  assert.notEqual(el('profile-card-view').textContent, cardNumber);
});

test('preview hides personal fields and never sends a reveal or save request', async t => {
  const {el,calls,submit} = await setup(t, {readOnly:true});
  assert.equal(el('profile-read-only').hidden, false);
  assert.equal(el('profile-student').value, '');
  assert.equal(el('profile-bank').value, '');
  assert.equal(el('profile-fields').disabled, true);
  el('profile-card-reveal').click(); submit(); await tick();
  assert.equal(calls.length, 1);
});

test('a save conflict preserves entered information and offers a guarded reload', async t => {
  const {el,set,submit} = await setup(t, {fetcher:async (url, options) => {
    if (options.method === 'PUT') return {ok:false,status:409,json:async()=>({detail:'财务信息已在其他页面更新，请重新加载后再修改'})};
    return {ok:true,json:async()=>({user:{username:'alice',role:'user'},groups:[],finance:{student_number:'old',bank_name:'',revision:1,editable:true}})};
  }});
  set('profile-student', 'draft'); submit(); await tick();
  assert.equal(el('profile-student').value, 'draft');
  assert.match(el('profile-status').textContent, /其他页面更新/);
  assert.equal(el('profile-retry').hidden, false);
  el('profile-retry').click(); await tick();
  assert.equal(el('profile-leave-dialog').open, true);
  el('profile-keep-editing').click(); await tick();
  assert.equal(el('profile-student').value, 'draft');
});
