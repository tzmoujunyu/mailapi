const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const root = path.resolve(__dirname, '../../mailapi_shared/static');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

async function page(t) {
  const dom = new JSDOM(read('access.html'), {url: 'https://example.test/access', runScripts: 'outside-only'});
  const w = dom.window, d = w.document;
  t.after(() => w.close());
  w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  w.HTMLDialogElement.prototype.close = function () { this.open = false; };
  const calls = [], state = {};
  w.fetch = async (url, options = {}) => {
    calls.push([url, options]);
    if (options.method === 'POST') return new Promise(resolve => { state.release = resolve; });
    return {ok: true, json: async () => url === '/api/auth/me'
      ? {user: {id: 'root', username: 'admin', role: 'admin'}} : {items: []}};
  };
  w.eval(read('account-subscription.js'));
  w.eval(read('access.js'));
  await flush();
  d.getElementById('add-user').click();
  d.getElementById('username').value = 'fixture-user';
  d.getElementById('user-role').value = 'user';
  return {w, d, calls, state};
}

test('account save ignores repeated submits and restores controls after success', async t => {
  const {w, d, calls, state} = await page(t);
  const form = d.getElementById('user-form'), save = form.querySelector('[type="submit"]');
  const submit = () => form.dispatchEvent(new w.Event('submit', {cancelable: true}));
  submit(); submit();
  assert.equal(calls.filter(([, opt]) => opt.method === 'POST').length, 1);
  assert.equal(form.getAttribute('aria-busy'), 'true');
  assert.equal(save.disabled, true);
  assert.equal(save.textContent, '正在提交…');
  state.release({ok: true, json: async () => ({})});
  await flush(); await flush();
  assert.equal(d.getElementById('user-dialog').open, false);
  assert.equal(save.disabled, false);
  assert.equal(save.textContent, '保存');
  assert.equal(form.hasAttribute('aria-busy'), false);
});

test('failed save keeps entered fields and permits an explicit retry', async t => {
  const {w, d, calls, state} = await page(t);
  const form = d.getElementById('user-form'), save = form.querySelector('[type="submit"]');
  form.dispatchEvent(new w.Event('submit', {cancelable: true}));
  state.release({ok: false, json: async () => ({detail: '用户名已存在'})});
  await flush();
  assert.equal(d.getElementById('user-dialog').open, true);
  assert.equal(d.getElementById('username').value, 'fixture-user');
  assert.equal(d.getElementById('user-error').textContent, '用户名已存在');
  assert.equal(save.disabled, false);
  form.dispatchEvent(new w.Event('submit', {cancelable: true}));
  assert.equal(calls.filter(([, opt]) => opt.method === 'POST').length, 2);
  state.release({ok: true, json: async () => ({})});
  await flush(); await flush();
});

test('management dialogs have a resolvable accessible title and tables support keyboard scrolling', () => {
  for (const name of ['access.html', 'admin.html']) {
    const dom = new JSDOM(read(name)), d = dom.window.document;
    for (const dialog of d.querySelectorAll('dialog')) {
      assert.ok(d.getElementById(dialog.getAttribute('aria-labelledby'))?.textContent.trim(), `${name}: ${dialog.id}`);
    }
    if (name === 'access.html') {
      assert.equal(d.querySelectorAll('.table-wrap[tabindex="0"][role="region"]').length, 3);
    }
    dom.window.close();
  }
});
