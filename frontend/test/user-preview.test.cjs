const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const read = name => fs.readFileSync(path.join(__dirname,'../../mailapi_shared/static',name),'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

function fixture(t, preview = true) {
  const dom = new JSDOM(`<html ${preview ? 'data-user-preview-id="alice" data-user-preview-name="Alice &lt;img&gt;"' : ''}><body>
    <nav><a id="resources" href="/">资源</a><a id="console" href="/admin?group_id=a">控制台</a><a id="api" href="/test-features#view-api2api">API</a><a id="finance" href="/test-features#view-finance">财务</a><a id="profile" href="/account">账户信息</a></nav>
    <div data-test-view="home"><button id="create">创建 API 密钥</button><button id="copy" title="复制密码">复制</button><button id="search">搜索</button><button id="reset">重置筛选</button><button id="copy-login" data-copy-type="login">复制账号</button>
    <button id="finance-apply">＋ 申请报销</button><button id="api-model-reset">重置</button><button id="api-log-reset">重置</button><button id="key-more" data-more-key="one">更多操作</button><button id="plan-copy" data-resource-copy="coding-plan">复制</button></div>
    <dialog><form><input id="project"><button type="submit">保存</button></form></dialog>
    <dialog><form role="search"><input id="keyword"><button type="button">搜索</button></form></dialog>
  </body></html>`, {url:'https://example.test/preview?user_id=alice',runScripts:'outside-only'});
  const w = dom.window, calls=[];
  t.after(()=>{w.dispatchEvent(new w.Event('pagehide'));w.close();});
  w.Response = Response; w.Request = Request;
  w.fetch = async (url,options={}) => {calls.push([String(url),options.method||'GET']); return new Response(JSON.stringify({settings:{size:20},items:[]}));};
  w.eval(read('user-preview.js'));
  return {w,d:w.document,calls};
}

test('preview banner identifies the target and every functional link retains the same scope',t=>{
  const {w,d}=fixture(t);
  assert.equal(d.querySelector('#user-preview-banner strong').textContent,'正在预览：Alice <img>');
  assert.equal(d.querySelector('#user-preview-banner img'),null);
  for(const id of ['resources','console','api','finance','profile']){
    const url=new URL(d.getElementById(id).href);
    assert.equal(url.searchParams.get('preview'),'1');
    assert.equal(url.searchParams.get('user_id'),'alice');
  }
  assert.equal(new URL(d.getElementById('console').href).searchParams.get('group_id'),'a');
  assert.equal(new URL(d.getElementById('api').href).hash,'#view-api2api');
  assert.equal(d.querySelector('[data-preview-exit]').getAttribute('href'),'/admin/access');
  assert.equal(w.SitePreview.readOnly,true);
});

test('mutations and credential copies are disabled while filters, account names and read dialogs remain usable',t=>{
  const {d}=fixture(t);
  assert.equal(d.getElementById('create').disabled,true);
  assert.equal(d.getElementById('copy').disabled,true);
  assert.match(d.getElementById('copy').title,/只读预览/);
  assert.equal(d.getElementById('project').disabled,true);
  for(const id of ['finance-apply','key-more','plan-copy'])assert.equal(d.getElementById(id).disabled,true,id);
  assert.equal(d.getElementById('keyword').disabled,false);
  for(const id of ['search','reset','api-model-reset','api-log-reset','copy-login'])assert.equal(d.getElementById(id).disabled,false,id);
});

test('fetches retain preview identity and rejected writes never reach the network',async t=>{
  const {w,calls}=fixture(t);
  await w.fetch('/api/finance/applications?page=2');
  assert.equal(calls[0][0],'/api/finance/applications?page=2&preview=1&user_id=alice');
  const denied=await w.fetch('/api/finance/applications',{method:'POST',body:'{}'});
  assert.equal(denied.status,403);assert.equal(calls.length,1);
  await w.fetch('/api/api2api/models',{method:'POST'});
  assert.deepEqual(calls[1],['/api/api2api/models?preview=1&user_id=alice','POST']);
  await w.fetch('/api/auth/logout',{method:'POST'});
  assert.equal(calls.length,2);
});

test('new controls and controllers re-enabling a button cannot bypass the read-only UI',async t=>{
  const {d}=fixture(t);
  const button=d.getElementById('create');button.disabled=false;
  const dynamic=d.createElement('button');dynamic.textContent='通过';d.body.append(dynamic);
  await flush();
  assert.equal(button.disabled,true);assert.equal(dynamic.disabled,true);
});

test('preview filters stay local and do not save account preferences',async t=>{
  const {w,calls}=fixture(t);
  w.eval(read('view-preferences.js'));
  await w.ViewPreferences.read('api-logs');
  w.ViewPreferences.save('api-logs',{size:50});
  await new Promise(resolve=>setTimeout(resolve,500));
  assert.equal((await w.ViewPreferences.read('api-logs')).size,50);
  assert.ok(calls.every(([,method])=>method==='GET'));
});

test('normal user pages keep their ordinary fetch and have no preview shell',t=>{
  const {w,d}=fixture(t,false);
  assert.equal(w.SitePreview,undefined);
  assert.equal(d.querySelector('#user-preview-banner'),null);
  assert.equal(d.getElementById('create').disabled,false);
});
