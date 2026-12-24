const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const source = fs.readFileSync(path.join(__dirname, '../../mailapi_shared/static/session.js'), 'utf8');

function setup(t) {
  const dom = new JSDOM('<body></body>', {url:'https://mail.example/account', runScripts:'outside-only'});
  const w = dom.window;
  t.after(() => w.close());
  w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  w.HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new w.Event('close')); };
  w.fetch = async () => ({ok:false, status:503});
  w.eval(source);
  return w;
}

test('password confirmation escapes its message and clears credentials after submit', async t => {
  const w = setup(t), result = w.SiteSecurity.confirmPassword('<img src=x> synthetic message');
  const dialog = w.document.querySelector('[aria-label="确认身份"]'), input = dialog.querySelector('input');
  assert.equal(dialog.querySelector('img'), null);
  assert.equal(input.type, 'password');
  input.value = 'synthetic-confirmation';
  dialog.querySelector('form').dispatchEvent(new w.Event('submit', {cancelable:true}));
  assert.equal(await result, 'synthetic-confirmation');
  assert.equal(input.value, '');
  assert.equal(dialog.isConnected, false);
  assert.equal(w.localStorage.length, 0);
});

test('early and late 401s keep their status but cannot interrupt a replacement session', async () => {
  const redirects = [];
  const window = {location:{assign:url => redirects.push(url)}, fetch:async () => ({status:401})};
  new Function('window','fetch',source)(window, async () => ({ok:false}));
  const stale = window.fetch('/api/finance/notifications');
  const finish = window.SiteSecurity.beginSessionChange();
  assert.equal((await stale).status,401);
  assert.equal((await window.fetch('/api/auth/me')).status,401);
  assert.equal(window.SiteSecurity.changingSession,true);
  assert.deepEqual(redirects,[]);
  finish(true);
  assert.equal(window.SiteSecurity.changingSession,false);
  assert.deepEqual(redirects,[]);

  const failed = window.SiteSecurity.beginSessionChange();
  assert.equal((await window.fetch('/api/auth/security/manage')).status,401);
  assert.deepEqual(redirects,[]);
  failed(false);
  assert.deepEqual(redirects,['/login']);
});

test('cancellation, abort and replacement erase inputs and never share a password between operations', async t => {
  const w = setup(t), controller = new w.AbortController();
  const first = w.SiteSecurity.confirmPassword('first', {signal:controller.signal});
  const old = w.document.querySelector('[aria-label="确认身份"]');
  old.querySelector('input').value = 'do-not-reuse';
  const second = w.SiteSecurity.confirmPassword('second');
  assert.equal(await first, null);
  assert.equal(old.querySelector('input').value, '');
  const dialog = w.document.querySelector('[aria-label="确认身份"]');
  dialog.querySelector('[data-cancel]').click();
  assert.equal(await second, null);
  const third = w.SiteSecurity.confirmPassword('third', {signal:controller.signal});
  controller.abort();
  assert.equal(await third, null);
  assert.equal(w.document.querySelector('[aria-label="确认身份"]'), null);
});
