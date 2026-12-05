const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { JSDOM } = require('jsdom');

function loginPage() {
  const html = readFileSync(join(__dirname, '../../mailapi_shared/static/login.html'), 'utf8');
  const dom = new JSDOM(html, { url: 'https://testserver/login?mode=admin', runScripts: 'outside-only' });
  for (const script of dom.window.document.querySelectorAll('script:not([src])')) dom.window.eval(script.textContent);
  return dom;
}

test('login accepts one submission and blocks repeated clicks or Enter', () => {
  const dom = loginPage();
  try {
    const { document, Event } = dom.window;
    const form = document.getElementById('login-form');
    const button = form.querySelector('button[type="submit"]');
    const first = new Event('submit', { cancelable: true });
    form.dispatchEvent(first);
    assert.equal(first.defaultPrevented, false);
    assert.equal(button.disabled, true);
    assert.equal(button.textContent, '正在登录…');
    assert.equal(form.getAttribute('aria-busy'), 'true');
    const repeated = new Event('submit', { cancelable: true });
    form.dispatchEvent(repeated);
    assert.equal(repeated.defaultPrevented, true);
    assert.equal(form.querySelector('[name="password"]').disabled, false);
    assert.equal(form.querySelector('[name="totp_code"]').disabled, false);
  } finally { dom.window.close(); }
});

test('returning through browser history restores the login button', () => {
  const dom = loginPage();
  try {
    const form = dom.window.document.getElementById('login-form');
    form.dispatchEvent(new dom.window.Event('submit', { cancelable: true }));
    dom.window.dispatchEvent(new dom.window.Event('pageshow'));
    const button = form.querySelector('button[type="submit"]');
    assert.equal(button.disabled, false);
    assert.equal(button.textContent, '登录');
    assert.equal(form.hasAttribute('aria-busy'), false);
    const retry = new dom.window.Event('submit', { cancelable: true });
    form.dispatchEvent(retry);
    assert.equal(retry.defaultPrevented, false);
  } finally { dom.window.close(); }
});
