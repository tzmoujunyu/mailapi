const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {JSDOM} = require('jsdom');

const root = path.resolve(__dirname, '../..');
const read = name => fs.readFileSync(path.join(root, 'mailapi_shared/static', name), 'utf8');
const pages = JSON.parse(execFileSync('uv', ['run', '--offline', '--python', '.venv/bin/python', 'python', '-c', `
import json
from pathlib import Path
from mailapi_shared.test_navigation import PAGES, prepare_workspace_page, page_controller
p = Path('mailapi_shared/static')
data = {name: {'html': prepare_workspace_page((p / file).read_text(), name), 'code': page_controller(p, name)} for name, file in PAGES.items()}
data['editor'] = {'code': page_controller(p, 'editor')}
print(json.dumps(data))
`], {cwd: root, env: {...process.env, UV_CACHE_DIR: '/private/tmp/mailapi-uv-cache'}, encoding: 'utf8'}));
const settle = () => new Promise(resolve => setTimeout(resolve, 0));

function fixture(t, {initial = 'features', real = false, previewUser = '', beforeMount} = {}) {
  const initialPath = previewUser ? '/preview?user_id=' + previewUser
    : {features: '/test-features', home: '/', access: '/admin/access', admin: '/admin', profile:'/account'}[initial];
  const dom = new JSDOM(real ? pages[initial].html : `<html><head><style data-test-page-style="${initial}"></style></head><body><div class="test-page-view" data-test-view="${initial}"><input id="draft"><div class="management-search"><input id="search"></div></div></body></html>`, {
    url: 'http://localhost' + initialPath, runScripts: 'outside-only', pretendToBeVisual: true,
  });
  const w = dom.window;
  t.after(() => { w.dispatchEvent(new w.Event('pagehide')); w.close(); });
  w.document.body.classList.add('test-ui-page', 'test-ui-' + initial);
  w.document.querySelector('[data-test-view]').dataset.testAccountId = previewUser || 'admin';
  if (previewUser) w.document.querySelector('[data-test-view]').dataset.testPreviewUser = previewUser;
  const sidebar = w.document.createElement('aside');
  sidebar.className = 'test-ui-sidebar';
  sidebar.innerHTML = '<nav class="test-ui-nav">' + Object.entries({
    '/test-features#view-overview': '主页', '/': '资源', '/admin/access': '账户', '/admin': '控制台',
    '/test-features#view-api2api': 'API', '/test-features#view-finance': '财务',
  }).map(([href, label]) => `<a href="${href}" aria-label="${label}"><span></span><span>${label}</span></a>`).join('') + '</nav><div class="test-ui-sidebar-footer"></div>';
  w.document.body.prepend(sidebar);
  w.scrollTo = () => {};
  w.Element.prototype.scrollIntoView = () => {};
  w.matchMedia = () => ({matches: false, addEventListener() {}});
  w.CSS = {escape: value => value};
  w.ResizeObserver = class {observe() {} disconnect() {}};
  w.HTMLDialogElement.prototype.showModal = function () {this.open = true;};
  w.HTMLDialogElement.prototype.close = function (value = '') {this.open = false; this.returnValue = value; this.dispatchEvent(new w.Event('close'));};
  const originalInsert = w.document.head.insertBefore.bind(w.document.head);
  w.document.head.insertBefore = (node, before) => {
    const result = originalInsert(node, before);
    if (node.tagName === 'LINK') queueMicrotask(() => node.dispatchEvent(new w.Event('load')));
    return result;
  };
  const intervals = [];
  w.setInterval = (callback, delay) => {intervals.push({callback, delay}); return intervals.length;};
  w.clearInterval = () => {};
  const calls = [], mounts = new Map(), contexts = new Map(), navigations = [];
  let blocked = false, fail = false, slow;
  const apiData = url => {
    if (url.startsWith('/api/auth/me')) return {user: {id: previewUser || 'admin', username: previewUser || 'admin', role: blocked || previewUser ? 'user' : 'admin'}, groups: [], ...(previewUser ? {preview:{user_id:previewUser,read_only:true}} : {})};
    if (url.startsWith('/api/auth/profile')) return {user:{id:previewUser||'admin',username:previewUser||'admin',role:'user'},groups:[],finance:{student_number:'0012345',bank_name:'测试支行',revision:1,editable:!previewUser,hidden:Boolean(previewUser)},read_only:Boolean(previewUser)};
    if (url === '/api/test-features/status') return {role: 'admin'};
    if (url === '/api/api2api/costs') return {settings:{enabled:false}};
    if (url === '/api/admin/api2api/operations') return {suppliers:[],accounts:[],bindings:[],channels:[],presets:{},metering:{enabled:false,revision:0}};
    if (url === '/api/admin/users') return {items: [{id: 'alice', username: 'alice', role: 'user'}]};
    if (url.includes('/usage')) return {items: [], requests: 0, prompt_tokens: 0, completion_tokens: 0, total_tokens: 0};
    if (url.includes('/config')) return {};
    return {items: [], server_time: Date.now() / 1000};
  };
  w.fetch = async input => {
    const url = String(input);
    calls.push(url);
    if (!url.startsWith('/api/')) {
      if (url === '/admin/access' && slow) await slow;
      const target = new URL(url, w.location);
      const name = {'/': 'home', '/preview': 'home', '/admin/access': 'access', '/admin': 'admin', '/test-features': 'features', '/account':'profile'}[target.pathname];
      const preview = target.pathname === '/preview' || target.searchParams.get('preview') === '1' ? ` data-test-preview-user="${target.searchParams.get('user_id')}"` : '';
      const identity = previewUser || 'admin';
      return {ok: !fail, url: 'http://localhost' + url, text: async () => real ? pages[name].html.replace('data-test-view="' + name + '"', 'data-test-view="' + name + '" data-test-account-id="' + identity + '"' + preview)
        : `<title>${name}</title><style data-test-page-style="${name}">.sample {color:red}</style><div class="test-page-view" data-test-view="${name}" data-test-account-id="${identity}"${preview}><input id="draft"><div class="management-search"><input id="search"></div></div>`};
    }
    return {ok: true, json: async () => apiData(url)};
  };
  if(previewUser){
    w.document.documentElement.dataset.userPreviewId=previewUser;
    w.document.documentElement.dataset.userPreviewName=previewUser;
    w.Response=Response;w.Request=Request;w.eval(read('user-preview.js'));
  }
  w.eval(read('test-ui.js'));
  w.eval(read('test-router.js').replace('export function ', 'function ').replace(/createWorkspaceRouter\(\);\s*$/, ''));
  const router = w.createWorkspaceRouter({navigateDocument: url => navigations.push(url), loadController: async name => ({mount(context) {
    contexts.set(name, context);
    mounts.set(name, (mounts.get(name) || 0) + 1);
    beforeMount?.(name,context);
    if (real) {
      w.eval(pages[name].code.replace('export function ', 'function ') + ';window.fixtureMount = mount;');
      w.fixtureMount(context);
    } else {
      context.setInterval(() => {context.document.querySelector('#draft').dataset.tick = 'yes';}, 1000);
      context.document.querySelector('#draft').dataset.page = name;
    }
  }})});
  return {w, router, calls, mounts, contexts, intervals, navigations, block: value => {blocked = value;}, fail: value => {fail = value;}, delay: value => {slow = value;}};
}

test('a cold page is not shown before its first data is ready, and repeated clicks share its controller', async t => {
  let release, started;
  const loaded = new Promise(resolve => {release=resolve;});
  const mounting = new Promise(resolve => {started=resolve;});
  const {w,router,mounts}=fixture(t,{beforeMount(name,context){if(name==='access'){
    context.window.WorkspacePage.waitUntil(loaded.then(()=>{context.document.querySelector('#draft').value='ready data';}));started();
  }}});
  await router.ready;
  const first=router.navigate('/admin/access');await mounting;
  assert.equal(w.document.querySelector('[data-test-view]').dataset.testView,'features');
  const repeated=router.navigate('/admin/access');await settle();
  assert.equal(mounts.get('access'),1);
  release();await Promise.all([first,repeated]);
  assert.equal(w.document.querySelector('[data-test-view]').dataset.testView,'access');
  assert.equal(w.document.querySelector('#draft').value,'ready data');
});

test('a slow initial page cannot block another destination or take it back after finishing',async t=>{
  let release;
  const {w,router}=fixture(t,{beforeMount(name,context){if(name==='features')context.window.WorkspacePage.waitUntil(new Promise(resolve=>{release=resolve;}));}});
  await settle();
  assert.equal(w.document.querySelector('[data-test-view]').hasAttribute('data-test-loading'),true);
  await router.navigate('/');
  assert.equal(w.location.pathname,'/');
  release();await router.ready;
  assert.equal(w.document.querySelector('[data-test-view]').dataset.testView,'home');
  assert.equal(w.document.querySelector('[data-test-view]').hasAttribute('data-test-loading'),false);
});

test('actual account rows finish loading before the page replaces the previous screen',async t=>{
  const {w,router}=fixture(t,{real:true});await router.ready;
  let release,requested;const waiting=new Promise(resolve=>{release=resolve;});const started=new Promise(resolve=>{requested=resolve;});
  const original=w.fetch;w.fetch=async(...args)=>{if(String(args[0])==='/api/admin/users'){requested();await waiting;}return original(...args);};
  const next=router.navigate('/admin/access');await started;
  assert.equal(w.document.querySelector('[data-test-view]').dataset.testView,'features');
  release();await next;
  assert.equal(w.document.querySelector('[data-test-view]').dataset.testView,'access');
  assert.match(w.document.getElementById('users').textContent,/alice/);
  assert.equal(w.document.querySelector('[data-test-view]').hasAttribute('data-test-loading'),false);
});

test('edits made while a destination loads are checked again before leaving',async t=>{
  let release,started;const response=new Promise(resolve=>{release=resolve;});const mounting=new Promise(resolve=>{started=resolve;});
  const {w,router,contexts}=fixture(t,{beforeMount(name,context){if(name==='access'){context.window.WorkspacePage.waitUntil(response);started();}}});
  await router.ready;let dirty=false,checks=0;
  contexts.get('features').window.ApiOperationsView={canLeave(){checks++;return !dirty;}};
  const next=router.navigate('/admin/access');await mounting;
  dirty=true;const field=w.document.getElementById('draft');field.value='new unsaved input';field.dispatchEvent(new w.Event('input',{bubbles:true}));
  release();await next;
  assert.equal(checks,2);assert.equal(w.location.pathname,'/test-features');assert.equal(field.value,'new unsaved input');
});

test('page and controller transfers overlap the mandatory session validation',async t=>{
  const {w,router,calls}=fixture(t);await router.ready;
  let release;const identity=new Promise(resolve=>{release=resolve;});const original=w.fetch;
  w.fetch=async(...args)=>{if(String(args[0])==='/api/auth/me')await identity;return original(...args);};
  const next=router.navigate('/admin/access');await settle();
  assert.ok(calls.includes('/admin/access'));
  assert.equal(w.document.querySelector('[data-test-view]').dataset.testView,'features');
  release();await next;assert.equal(w.location.pathname,'/admin/access');
});

test('finance does not wait for the API gateway, and the API cost data is requested with its other core data',async t=>{
  const {w,router,calls}=fixture(t,{initial:'home',real:true});await router.ready;
  await router.navigate('/test-features#view-finance');
  assert.equal(w.document.querySelector('.workspace-view.active').dataset.view,'finance');
  assert.ok(!calls.includes('/api/api2api/engine'));
  assert.ok(!calls.includes('/api/admin/api2api/config'));
  assert.ok(!calls.includes('/api/api2api/keys'));
  let release;const engine=new Promise(resolve=>{release=resolve;});const original=w.fetch;
  w.fetch=async(...args)=>{if(String(args[0])==='/api/api2api/engine')await engine;return original(...args);};
  const next=router.navigate('/test-features#view-api2api');await settle();await settle();
  assert.ok(calls.includes('/api/api2api/costs'));
  assert.equal(w.document.querySelector('.workspace-view.active').dataset.view,'finance');
  release();await next;assert.equal(w.document.querySelector('.workspace-view.active').dataset.view,'api2api');
});

test('all sidebar routes keep the same shell and cached page state, with one controller per page', async t => {
  const f = fixture(t);
  const {w, router, mounts, contexts, intervals} = f;
  await router.ready;
  const header = w.document.querySelector('.test-ui-header');
  const sidebar = w.document.querySelector('.test-ui-sidebar');
  header.querySelector('.test-ui-dock-toggle').click();
  const first = w.document.querySelector('[data-test-view]');
  first.querySelector('#draft').value = 'unsaved';
  for (const url of ['/', '/admin/access', '/admin', '/test-features#view-api2api', '/test-features#view-finance', '/test-features#view-overview']) {
    await router.navigate(url);
    assert.equal(w.document.querySelector('.test-ui-header'), header);
    assert.equal(w.document.querySelector('.test-ui-sidebar'), sidebar);
    assert.equal(header.querySelector('.test-ui-dock-toggle').getAttribute('aria-expanded'), 'true');
    assert.equal(w.document.querySelectorAll('[data-test-view]').length, 1);
    assert.equal(w.document.querySelector('[aria-current="page"]').href, new URL(url, w.location).href);
  }
  assert.equal(w.document.querySelector('[data-test-view]'), first);
  assert.equal(first.querySelector('#draft').value, 'unsaved');
  assert.deepEqual([...mounts.values()], [1, 1, 1, 1]);
  assert.equal(contexts.get('access').document.querySelector('#draft').dataset.page, 'access');
  intervals.forEach(timer => timer.callback());
  assert.equal(first.querySelector('#draft').dataset.tick, 'yes');
  assert.equal(contexts.get('home').document.querySelector('#draft').dataset.tick, undefined);
  assert.equal(contexts.get('access').document.hidden, true);
  assert.equal(w.document.querySelector('.test-ui-header-search #search').isConnected, true);
  assert.equal(w.document.querySelector('[data-test-page-style="access"]').media, 'not all');
  assert.equal(w.document.querySelector('[data-test-page-style="features"]').media, '');
});

test('rapid navigation, failed requests, and revoked permissions cannot replace the current view', async t => {
  const f = fixture(t);
  await f.router.ready;
  let release;
  f.delay(new Promise(resolve => {release = resolve;}));
  const older = f.router.navigate('/admin/access');
  await settle();
  await f.router.navigate('/admin');
  release();
  await older;
  assert.equal(f.w.location.pathname, '/admin');
  assert.equal(f.mounts.has('access'), false);
  f.fail(true);
  await f.router.navigate('/');
  assert.equal(f.w.document.querySelector('[data-test-view]').dataset.testView, 'admin');
  f.fail(false);
  await f.router.navigate('/admin/access');
  await f.router.navigate('/');
  f.block(true);
  await f.router.navigate('/admin/access');
  assert.equal(f.w.location.pathname, '/');
  assert.equal(f.w.document.querySelector('[data-test-view]').dataset.testView, 'home');
  assert.equal(f.mounts.get('access'), 1);
});

test('cached views and feature hashes retain separate scroll positions and use global preferences', async t => {
  const {w, router, contexts}=fixture(t);
  const preferences={read:async()=>({}),save(){}};w.ViewPreferences=preferences;
  w.scrollTo=options=>{w.scrollY=options.top;};
  await router.ready;
  assert.equal(contexts.get('features').window.ViewPreferences,preferences);
  w.scrollY=100;await router.navigate('/');assert.equal(w.scrollY,0);
  w.scrollY=500;await router.navigate('/test-features#view-finance');assert.equal(w.scrollY,0);
  const dialog=w.document.createElement('dialog');w.document.querySelector('[data-test-view]').append(dialog);dialog.showModal();
  w.scrollY=900;await router.navigate('/test-features#view-api2api');assert.equal(w.scrollY,0);assert.equal(dialog.open,false);
  w.scrollY=300;await router.navigate('/test-features#view-finance');assert.equal(w.scrollY,900);
  w.scrollY=950;await router.navigate('/');assert.equal(w.scrollY,500);
  await router.navigate('/test-features#view-api2api');assert.equal(w.scrollY,300);
  await router.navigate('/test-features#view-overview');assert.equal(w.scrollY,100);
  w.scrollY=250;await router.navigate('/test-features#view-overview');assert.equal(w.scrollY,250);
});

test('browser back and forward restore content without remounting or rebuilding navigation', async t => {
  const {w, router, mounts} = fixture(t);
  await router.ready;
  await router.navigate('/admin/access');
  await router.navigate('/admin');
  const change = () => new Promise(resolve => w.addEventListener('test:navigation', resolve, {once: true}));
  let navigated = change();
  w.history.back();
  await navigated;
  assert.equal(w.document.querySelector('[data-test-view]').dataset.testView, 'access');
  navigated = change();
  w.history.forward();
  await navigated;
  assert.equal(w.document.querySelector('[data-test-view]').dataset.testView, 'admin');
  assert.equal(mounts.get('access'), 1);
  assert.equal(mounts.get('admin'), 1);
});

test('draft leave guard keeps the current URL and page until the user agrees to leave', async t => {
  const {w, router, contexts, mounts} = fixture(t);
  await router.ready;
  await router.navigate('/test-features#view-finance');
  const current = w.location.href;
  let allow = false, checks = 0;
  contexts.get('features').window.FinanceDrafts = {async canLeave() {checks++; return allow;}};
  await router.navigate('/test-features#view-api2api');
  await router.navigate('/admin/access');
  assert.equal(w.location.href, current);
  assert.equal(mounts.has('access'), false);
  w.history.replaceState(null, '', '/');
  await router.navigate('/', {push: false});
  assert.equal(w.location.href, current);
  assert.equal(w.document.querySelector('[data-test-view]').dataset.testView, 'features');
  allow = true;
  await router.navigate('/admin/access');
  assert.equal(w.location.pathname, '/admin/access');
  assert.equal(checks, 4);
});

test('usage tip edits block page switches and browser history navigation until the editor permits leaving', async t => {
  const {w, router, contexts, mounts} = fixture(t, {initial: 'admin'});
  await router.ready;
  const current = w.location.href;
  let resolve;
  contexts.get('admin').window.CodexTipEditor = {canLeave: () => new Promise(done => { resolve = done; })};
  let navigation = router.navigate('/admin/access');
  await settle();
  assert.equal(mounts.has('access'), false);
  resolve(false); await navigation;
  assert.equal(w.location.href, current);
  w.history.replaceState(null, '', '/');
  navigation = router.navigate('/', {push: false});
  await settle();
  resolve(false); await navigation;
  assert.equal(w.location.href, current);
  navigation = router.navigate('/admin/access');
  await settle();
  resolve(true); await navigation;
  assert.equal(w.location.pathname, '/admin/access');
});

test('global website and scoped finance announcements guard navigation before changing a page', async t => {
  const {w,router,contexts,mounts}=fixture(t);
  await router.ready;
  w.SiteAnnouncementEditor={canLeave:async()=>false};
  await router.navigate('/admin');assert.equal(mounts.has('admin'),false);
  w.SiteAnnouncementEditor={canLeave:async()=>true};
  await router.navigate('/test-features#view-finance');
  contexts.get('features').window.FinanceAnnouncementEditor={canLeave:async()=>false};
  await router.navigate('/test-features#view-api2api');assert.equal(w.location.hash,'#view-finance');
  w.history.replaceState(null,'','/admin');await router.navigate('/admin',{push:false});
  assert.equal(w.location.pathname,'/test-features');assert.equal(w.location.hash,'#view-finance');
  contexts.get('features').window.FinanceAnnouncementEditor={canLeave:async()=>true};
  await router.navigate('/admin');assert.equal(w.location.pathname,'/admin');
});

test('actual resources, accounts, console, API and finance controllers work together in the persistent shell', async t => {
  const {w, router, mounts, calls} = fixture(t, {real: true});
  await router.ready;
  await settle();
  for (const [url, expected] of [['/admin/access', 'access'], ['/admin', 'admin'], ['/', 'home'], ['/test-features#view-finance', 'features'], ['/test-features#view-api2api', 'features']]) {
    await router.navigate(url);
    await settle();
    assert.equal(w.document.querySelector('[data-test-view]').dataset.testView, expected);
    assert.equal(w.document.querySelector('.test-navigation-status').hidden, true);
    assert.equal(w.document.querySelectorAll('.test-ui-header').length, 1);
    if (expected === 'features') assert.equal(w.document.querySelector('.workspace-view.active').dataset.view, url.split('#view-')[1]);
  }
  assert.equal(mounts.size, 4);
  assert.ok(calls.includes('/api/admin/users'));
  assert.ok(calls.includes('/api/accounts?include_groups=1'));
  assert.ok(calls.includes('/api/finance/applications'));
  assert.ok(calls.includes('/api/api2api/costs'));
  assert.ok(!calls.some(url => url.includes('gpt-password') || url.includes('totp-code')));
  assert.ok(!w.document.getElementById('api-key-status').textContent);
});

test('API operations participate in the persistent shell leave decision',async t=>{
  const {w,router,contexts}=fixture(t,{real:true});await router.ready;
  await router.navigate('/test-features#view-api2api');await settle();
  const operations=contexts.get('features').window.ApiOperationsView;let decide;
  operations.canLeave=()=>new Promise(resolve=>{decide=resolve;});
  const blocked=router.navigate('/');await settle();
  assert.equal(w.location.pathname,'/test-features');decide(false);await blocked;
  assert.equal(w.document.querySelector('[data-test-view]').dataset.testView,'features');
  const accepted=router.navigate('/');await settle();decide(true);await accepted;
  assert.equal(w.document.querySelector('[data-test-view]').dataset.testView,'home');
});

test('shared reimbursement notifications reach the mounted finance view and page changes refresh the header', async t => {
  const {w,router,calls,contexts}=fixture(t,{real:true});
  await router.ready;
  await router.navigate('/test-features#view-finance');await settle();
  w.document.dispatchEvent(new w.CustomEvent('finance:open-application',{detail:{id:'notice-app'}}));
  await settle();await settle();
  assert.ok(calls.includes('/api/finance/applications/notice-app/history'));
  assert.equal(w.document.getElementById('fin-detail-dialog').open,true);
  w.document.getElementById('fin-detail-dialog').close();
  let refreshed=0;
  w.document.addEventListener('finance:notifications-changed',()=>refreshed++);
  contexts.get('features').document.dispatchEvent(new w.CustomEvent('finance:notifications-changed'));
  assert.equal(refreshed,1);
  await router.navigate('/');
  const before=calls.filter(url=>url.endsWith('/notice-app/history')).length;
  w.document.dispatchEvent(new w.CustomEvent('finance:open-application',{detail:{id:'notice-app'}}));await settle();
  assert.equal(calls.filter(url=>url.endsWith('/notice-app/history')).length,before);
});

test('the lazy real editor keeps its console scope and is reused after leaving and returning', async t => {
  const {w, router, mounts} = fixture(t, {real: true});
  await router.ready;
  await router.navigate('/admin');
  await settle();
  w.document.getElementById('codex-tips-tab').click();
  w.document.getElementById('add-codex-tip').click();
  await settle();
  const vendor = w.document.querySelector('script[src="/static/vendor/tiptap/tiptap.js"]');
  assert.ok(vendor);
  w.eval(read('vendor/tiptap/tiptap.js'));
  const RealEditor = w.MailapiTiptap.Editor;
  let editor;
  w.MailapiTiptap.Editor = class extends RealEditor {constructor(options) {super(options); editor = this;}};
  t.after(() => editor?.destroy());
  vendor.dispatchEvent(new w.Event('load'));
  await settle();
  w.eval(read('shared-content-editor.js'));
  w.document.querySelector('script[src="/static/shared-content-editor.js"]').dispatchEvent(new w.Event('load'));
  await settle();
  assert.equal(w.document.querySelectorAll('.ProseMirror').length, 1);
  assert.equal(w.document.getElementById('codex-tip-save').disabled, false);
  w.document.getElementById('codex-tip-cancel').click();
  await router.navigate('/admin/access');
  await router.navigate('/admin');
  await settle();
  w.document.getElementById('add-codex-tip').click();
  await settle();
  assert.equal(w.document.querySelectorAll('.ProseMirror').length, 1);
  assert.equal(mounts.get('editor'), 1);
  assert.equal(w.document.getElementById('codex-tip-save').disabled, false);
});

test('entering preview replaces the document so administrator shell state cannot leak into it', async t => {
  const {w, router, contexts, calls, navigations} = fixture(t, {real: true, initial: 'access'});
  await router.ready;
  await settle();
  const header = w.document.querySelector('.test-ui-header');
  w.document.querySelector('[data-account-details="alice"]').click();
  const link = w.document.querySelector('#account-summary-preview[href="/preview?user_id=alice"]');
  assert.ok(link);
  link.click();
  await settle(); await settle();
  assert.equal(w.document.querySelector('.test-ui-header'), header);
  assert.equal(navigations[0], 'http://localhost/preview?user_id=alice');
  assert.equal(w.document.querySelector('[data-test-view]').dataset.testView, 'access');
  assert.equal(contexts.has('home'), false);
  assert.equal(calls.some(url => url.includes('/api/accounts?') && url.includes('preview=1')), false);
});

test('preview keeps its subject across resources, console, API, finance and cached returns', async t => {
  const {w,router,contexts,calls,navigations} = fixture(t,{initial:'home',previewUser:'alice'});
  await router.ready;
  for (const path of ['/admin','/test-features#view-api2api','/test-features#view-finance','/']) {
    await router.navigate(path);
    assert.equal(new URL(w.location.href).searchParams.get('user_id'),'alice');
    assert.equal(new URL(w.location.href).searchParams.get('preview'),'1');
    const view=w.document.querySelector('[data-test-view]');
    assert.equal(view.dataset.testPreviewUser,'alice');
    assert.equal(contexts.get(view.dataset.testView).window.__PREVIEW_USER_ID__,'alice');
  }
  assert.ok(calls.includes('/api/auth/me?preview=1&user_id=alice'));
  await router.navigate('http://localhost/',{push:false});
  assert.equal(navigations.at(-1),'http://localhost/');
  await router.navigate('/preview?user_id=bob',{push:false});
  assert.equal(navigations.at(-1),'http://localhost/preview?user_id=bob');
});

test('console group scopes mount separate views and returning never reuses another group DOM', async t => {
  const {w,router,mounts} = fixture(t);
  await router.ready;
  await router.navigate('/admin?group_id=a');
  const a = w.document.querySelector('[data-test-view]');
  a.querySelector('#draft').value = 'scope-a';
  await router.navigate('/admin?group_id=b');
  const b = w.document.querySelector('[data-test-view]');
  assert.notEqual(a,b);
  assert.notEqual(b.querySelector('#draft').value,'scope-a');
  await router.navigate('/admin?group_id=a');
  assert.equal(w.document.querySelector('[data-test-view]'),a);
  assert.equal(a.querySelector('#draft').value,'scope-a');
  await router.navigate('/admin');
  assert.notEqual(w.document.querySelector('[data-test-view]'),a);
  assert.equal(mounts.get('admin'),3);
});

test('direct preview entry mounts the new resource controller with the selected user scope', async t => {
  const {w, router, calls, contexts} = fixture(t, {real: true, initial: 'home', previewUser: 'alice'});
  await router.ready;
  await settle();
  assert.equal(contexts.get('home').window.__PREVIEW_USER_ID__, 'alice');
  assert.ok(calls.includes('/api/accounts?include_groups=1&preview=1&user_id=alice'));
  assert.ok(!calls.includes('/api/accounts'));
  const preview = w.document.querySelector('[data-test-view]');
  await router.navigate('/');
  await router.navigate('/preview?user_id=alice');
  assert.equal(w.document.querySelector('[data-test-view]'), preview);
});

test('account information joins persistent navigation and unsaved edits can stop or allow leaving', async t => {
  const {w,router} = fixture(t, {real:true});
  await router.ready;
  await router.navigate('/account');
  assert.equal(w.location.pathname, '/account');
  const student=w.document.getElementById('profile-student');
  assert.equal(student.value, '0012345');
  assert.equal(w.document.getElementById('account-finance-form').hidden,true);
  w.document.getElementById('profile-edit').click();
  student.value='unsaved';student.dispatchEvent(new w.Event('input'));
  let leaving=router.navigate('/');await settle();
  assert.equal(w.document.getElementById('profile-leave-dialog').open,true);
  w.document.getElementById('profile-keep-editing').click();await leaving;
  assert.equal(w.location.pathname,'/account');assert.equal(student.value,'unsaved');
  leaving=router.navigate('/admin');await settle();
  w.document.getElementById('profile-discard').click();await leaving;
  assert.equal(w.location.pathname,'/admin');assert.equal(w.document.body.classList.contains('test-ui-profile'),false);
  await router.navigate('/account');assert.equal(w.document.getElementById('profile-student').value,'0012345');
});

test('account information keeps the selected preview identity and hides all financial fields', async t => {
  const {w,router,calls}=fixture(t,{real:true,initial:'home',previewUser:'alice'});
  await router.ready;await router.navigate('/account');
  assert.equal(w.location.pathname,'/account');
  assert.equal(new URL(w.location).searchParams.get('user_id'),'alice');
  assert.equal(w.document.getElementById('profile-fields').disabled,true);
  assert.equal(w.document.getElementById('profile-student').value,'');
  assert.ok(calls.includes('/api/auth/profile?preview=1&user_id=alice'));
});
