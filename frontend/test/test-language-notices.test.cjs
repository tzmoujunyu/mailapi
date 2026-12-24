const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const root = path.resolve(__dirname, '../../mailapi_shared/static');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');

test('every test page switches languages and restores its original interface text', async t => {
  for (const name of ['login.html', 'login-security.html', 'account-profile.html', 'index.html', 'access.html', 'admin.html', 'test-features.html']) {
    const dom = new JSDOM(read(name), {url: 'http://localhost/login', runScripts: 'outside-only', pretendToBeVisual: true});
    t.after(() => dom.window.close());
    const w = dom.window;
    w.eval(read('test-i18n-en.js'));
    w.eval(read('test-i18n.js'));
    const heading = w.document.querySelector('h1');
    const original = heading.textContent;
    await w.SiteLanguage.set('en');
    assert.equal(w.document.documentElement.lang, 'en');
    assert.notEqual(heading.textContent, original, name);
    const leftovers = new Set();
    for (const element of w.document.querySelectorAll('*')) {
      if (element.closest('script,style,code,[data-language="zh-CN"]')) continue;
      const labels = [...element.childNodes].filter(node => node.nodeType === 3).map(node => node.data.trim());
      for (const attr of ['title', 'placeholder', 'aria-label', 'alt']) labels.push(element.getAttribute(attr));
      for (const label of labels) if (/\p{Script=Han}/u.test(label)) leftovers.add(label);
    }
    assert.deepEqual([...leftovers], [], name);
    await w.SiteLanguage.set('zh-CN');
    assert.equal(heading.textContent, original, name);
  }
});

test('live security, account and invoice labels round trip without translating account data', async t => {
  const dom = new JSDOM(read('login-security.html'), {url: 'http://localhost/login', runScripts: 'outside-only', pretendToBeVisual: true});
  t.after(() => dom.window.close());
  const w = dom.window;
  w.eval(read('test-i18n-en.js'));
  w.eval(read('test-i18n.js'));
  const name = w.document.getElementById('login-username');
  name.textContent = '恢复码';
  const labels = [
    '剩余 8 个恢复码。只在生成时显示，请离线妥善保存。重新生成会让旧码全部失效。',
    '最近活动 12:34', '确认退出 Edge · Windows（登录时间 12:34）？其他登录将保留。',
    '验证过于频繁，请 15 秒后重试', '1–25 / 32 个账户', '发票 2 · 中国普通发票信息', '20 张发票',
    '退出 Chrome · macOS（登录时间 12:34）', '上次保存 12:34', '排查编号：abc123',
    '已续用原授权链接。链接剩余 2 分 30 秒。有效期内可关闭后重开同一账号，提交原返回链接；重新获取将作废旧链接。',
    '已添加 2 把 Key · 跳过重复 1 把；下一步点击“获取模型 / 批量接入”。',
    '授权记录到期：26.12.10 (原记录已到期)', '已选择 2 / 200 · 找到 42 个模型'
  ];
  await w.SiteLanguage.set('en');
  const nodes = labels.map(label => {
    const el = w.document.createElement('span');
    el.textContent = label;
    w.document.body.append(el);
    return el;
  });
  await new Promise(resolve => w.requestAnimationFrame(() => w.requestAnimationFrame(resolve)));
  for (const el of nodes) assert.doesNotMatch(el.textContent, /\p{Script=Han}/u);
  assert.match(nodes[0].textContent, /8 recovery codes/);
  assert.equal(name.textContent, '恢复码');
  await w.SiteLanguage.set('zh-CN');
  assert.deepEqual(nodes.map(el => el.textContent), labels);
});

test('changing languages keeps invoice data, attachment names and submission locks intact', async t => {
  const dom = new JSDOM(read('test-features.html'), {url:'http://localhost/test-features', runScripts:'outside-only', pretendToBeVisual:true});
  t.after(() => dom.window.close());
  const w = dom.window, el = id => w.document.getElementById(id);
  for (const script of ['test-i18n-en.js','test-i18n.js','test-finance-invoices.js']) w.eval(read(script));
  el('finance-dialog').open = true;
  w.FinanceInvoices.fill({files:[{kind:'invoice', id:'first', original_name:'账户安全'}]});
  el('fin-inv-number').value = '00001234';
  el('fin-inv-confirm').checked = true;
  el('finance-submit').disabled = true;
  for (const [lang, count] of [['en', '1 invoice'], ['zh-CN', '1 张发票']]) {
    await w.SiteLanguage.set(lang);
    assert.equal(el('fin-invoices-count').textContent, count);
    assert.equal(el('fin-invoice-cards').querySelector('.fin-attachment-name').textContent, '账户安全');
    assert.equal(el('fin-inv-number').value, '00001234');
    assert(el('fin-inv-confirm').checked);
    assert(el('finance-submit').disabled);
  }
});

test('translation handles dynamic controls while preserving resource data, input values and rich text', async t => {
  const dom = new JSDOM('<html data-theme-account="signed-in"><body><h1>主页</h1><input value="密码"><div class="resource-name">主页</div><div contenteditable>保存</div><table><tbody><tr><td>用户名</td><td><button>保存</button></td></tr></tbody></table><section></section></body></html>', {url: 'http://localhost/', runScripts: 'outside-only', pretendToBeVisual: true});
  t.after(() => dom.window.close());
  const w = dom.window, calls = [];
  w.fetch = async (url, options) => { calls.push([url, JSON.parse(options.body)]); return {ok: true}; };
  w.eval(read('test-i18n-en.js'));
  w.eval(read('test-i18n.js'));
  await w.SiteLanguage.set('en');
  assert.deepEqual(calls[0], ['/api/test-ui/preferences', {language: 'en'}]);
  assert.equal(w.document.querySelector('button').textContent, 'Save');
  assert.equal(w.document.querySelector('td').textContent, '用户名');
  assert.equal(w.document.querySelector('input').value, '密码');
  assert.equal(w.document.querySelector('.resource-name').textContent, '主页');
  assert.equal(w.document.querySelector('[contenteditable]').textContent, '保存');
  w.document.querySelector('section').innerHTML = '<button>新增公告</button><strong data-i18n-skip>新增公告</strong>';
  await new Promise(resolve => w.requestAnimationFrame(resolve));
  assert.equal(w.document.querySelector('section button').textContent, 'New announcement');
  assert.equal(w.document.querySelector('section strong').textContent, '新增公告');
  w.fetch = async () => ({ok: false});
  await assert.rejects(w.SiteLanguage.set('zh-CN'));
  assert.equal(w.document.documentElement.lang, 'en');
});

test('notification content is rendered as text and read receipts use the displayed revision', async t => {
  const dom = new JSDOM('<html lang="zh-CN"><body><div class="test-ui-header-actions"></div></body></html>', {url: 'http://localhost/', runScripts: 'outside-only'});
  t.after(() => dom.window.close());
  const w = dom.window, calls = [];
  w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  w.HTMLDialogElement.prototype.close = function () { this.open = false; };
  const item = {id: 'notice', title: '<img src=x onerror=alert(1)>', body: '<script>bad()</script>', updated_at: '2026-11-19', revision: 3, unread: true};
  w.fetch = async (url, options = {}) => { calls.push([url, options]); return {ok: true, json: async () => ({items: [item], can_manage: false})}; };
  w.eval(read('test-notifications.js'));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(w.document.querySelector('img'), null);
  assert.equal(w.document.querySelector('[data-create]').hidden, true);
  w.document.querySelector('.site-notice-title').click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(w.document.querySelector('[data-body]').textContent, item.body);
  assert.deepEqual(JSON.parse(calls.find(([url]) => url.endsWith('/read'))[1].body), {items: [{id: 'notice', revision: 3}]});
});

test('finance notices show safe historical results and open the authorized application after navigation',async t=>{
  const dom=new JSDOM('<html lang="zh-CN"><body><div class="test-ui-header-actions"></div></body></html>',{url:'http://localhost/',runScripts:'outside-only'});
  t.after(()=>dom.window.close());const w=dom.window,calls=[];let hasRead=false,navigated='',opened='';
  const item={id:12,application_id:'app-1',kind:'reviewed',version:1,current_version:2,current_status:'pending',created_at:'2026-11-22T00:00:00Z',unread:true,payload:{project:'<img src=x>',amount:'12.50',result:'rejected',note:'<script>bad()</script>'}};
  w.HTMLDialogElement.prototype.showModal=function(){this.open=true;};w.HTMLDialogElement.prototype.close=function(){this.open=false;};
  w.TestNavigation={navigate:async url=>{navigated=url;}};w.document.addEventListener('finance:open-application',event=>{opened=event.detail.id;});
  w.fetch=async(url,options={})=>{calls.push([url,options]);if(url==='/api/finance/notifications/read')hasRead=true;return {ok:true,json:async()=>url.startsWith('/api/finance/notifications?')?{items:[{...item,unread:!hasRead}],total:1,unread_count:hasRead?0:1,max_id:12}:{items:[],can_manage:false}};};
  w.eval(read('test-notifications.js'));
  await new Promise(resolve=>setImmediate(resolve));
  w.document.querySelector('[data-notice-tab="finance"]').click();await new Promise(resolve=>setImmediate(resolve));
  assert.match(w.document.querySelector('.finance-notice-items').textContent,/申请当前状态: 待审核/);
  assert.equal(w.document.querySelector('img'),null);assert.equal(w.document.querySelector('script'),null);
  w.document.querySelector('.finance-notice-items button').click();await new Promise(resolve=>setImmediate(resolve));await new Promise(resolve=>setImmediate(resolve));
  assert.equal(navigated,'/test-features#view-finance');assert.equal(opened,'app-1');
  assert.deepEqual(JSON.parse(calls.find(([url])=>url==='/api/finance/notifications/read')[1].body),{ids:[12]});
});
