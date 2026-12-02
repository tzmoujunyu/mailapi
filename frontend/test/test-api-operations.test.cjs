const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {JSDOM}=require('jsdom');
const read=name=>fs.readFileSync(path.resolve(__dirname,'../../mailapi_shared/static',name),'utf8');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function fixture(t,admin=true){
 const dom=new JSDOM(read('test-features.html'),{url:'http://localhost/test-features#view-api2api',runScripts:'outside-only'});t.after(()=>dom.window.close());
 const w=dom.window,el=id=>w.document.getElementById(id),calls=[];
 for(const d of w.document.querySelectorAll('dialog')){d.showModal=()=>d.setAttribute('open','');d.close=()=>{d.removeAttribute('open');d.dispatchEvent(new w.Event('close'));};}
 const limit={token_limit:null,amount_limit:null,revision:0};
 const usage={month:'2026-12',monthly:{tokens:40,amount:'0.00023',unpriced:1},lifetime:{tokens:40,amount:'0.00023',unpriced:1},active:0,pending:0,limits:limit};
 const overview={suppliers:[{id:'supplier',name:'测试服务商',kind:'manual',enabled:true,revision:1}],accounts:[{id:'account',supplier_id:'supplier',name:'实验采购',billing_group:'standard',sync_enabled:false,revision:1}],bindings:[],channels:[{id:1,name:'上游渠道',base_url:'https://example.com',models:'test-model',type:1,status:1,revision:'channel-v1'}],metering:{enabled:true,revision:1},presets:{manual:{name:'其他服务商',website:''},qiqi:{name:'七七 AI',website:'https://api.key77qiqi.xyz'}}};
 w.fetch=async(url,options={})=>{
  calls.push([url,options]);let body;
  if(options.method&&options.method!=='GET')body={ok:true};
  else if(url==='/api/admin/api2api/operations')body=overview;
  else if(url.endsWith('/operations/users'))body={items:[{id:'alice',username:'Alice',note:'实验组',usage}]};
  else if(url.includes('/prices'))body={items:[{id:'price',model:'test-model',approved:false,current:false,rule:{mode:'token',tiers:[{max_input_tokens:null,rates:{input:'1',output:'2'}}]},source:'official-page',observed_at:'2026-12-02T00:00:00Z'}],quotes:[{model:'test-model',raw:{script:'<script>doNotRun()</script>'}}]};
  else body={settings:{enabled:true,revision:1},summary:usage,records:{items:[],page:1,page_size:20,total:0}};
  return {ok:true,json:async()=>body};
 };
 w.eval(read('test-api-operations.js'));w.ApiOperationsView.start(admin);
 const submit=()=>el('api-ops-form').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
 return {w,el,calls,submit,overview};
}

test('personal costs show supplier CNY and keep admin data private',async t=>{
 const {w,el,calls}=fixture(t,false);await w.ApiOperationsView.refresh();
 assert.equal(el('api-ops-admin').hidden,true);assert.match(el('api-ops-summary').textContent,/¥0.00023/);
 assert.equal(el('api-limits-unlimited').closest('section').hidden,true);
 assert.equal(el('api-model-recharge').parentElement.hidden,true);
 assert.ok(calls.every(([url])=>!url.startsWith('/api/admin/')));
 el('api-ops-my-costs').click();await tick();assert.equal(el('api-ops-dialog').open,true);
 assert.match(el('api-ops-body').textContent,/暂无计价记录/);
});

test('account limits preserve blank as unlimited and zero as a real limit',async t=>{
 const {w,el,calls,submit}=fixture(t);await w.ApiOperationsView.refresh();
 w.document.querySelector('[data-ops-limits="alice"]').click();
 el('api-ops-form').elements.token_limit.value='0';el('api-ops-form').elements.amount_limit.value='';submit();await tick();
 const call=calls.find(([url,o])=>url.endsWith('/alice/limits')&&o.method==='PUT');
 assert.deepEqual(JSON.parse(call[1].body),{token_limit:0,amount_limit:null,revision:0});
 assert.equal(el('api-ops-dialog').open,false);
});

test('quote review escapes raw data and manual simple prices do not require JSON editing',async t=>{
 const {w,el,calls,submit}=fixture(t);await w.ApiOperationsView.refresh();
 w.document.querySelector('[data-ops-prices="account"]').click();await tick();
 assert.match(el('api-ops-body').textContent,/待确认/);assert.equal(el('api-ops-body').querySelector('script'),null);
 w.document.querySelector('[data-ops-manual="price"]').click();const f=el('api-ops-form');
 assert.equal(f.elements.input.value,'1');assert.equal(f.elements.output.value,'2');
 f.elements.cache_read.value='0.1';submit();await tick();
 const call=calls.find(([url,o])=>url.endsWith('/account/prices')&&o.method==='POST');
 assert.deepEqual(JSON.parse(call[1].body).rule,{mode:'token',tiers:[{max_input_tokens:null,rates:{input:'1',output:'2',cache_read:'0.1'}}]});
});

test('unsaved edits require an explicit discard and channel editing never exposes old keys',async t=>{
 const {w,el}=fixture(t);await w.ApiOperationsView.refresh();
 w.document.querySelector('[data-ops-channel="1"]').click();
 assert.equal(el('api-ops-form').elements.api_key.value,'');
 el('api-ops-form').elements.name.value='edited';el('api-ops-form').dispatchEvent(new w.Event('input',{bubbles:true}));
 el('api-ops-close').click();assert.equal(el('api-ops-dialog').open,true);assert.equal(el('api-ops-discard').hidden,false);
 el('api-ops-keep').click();assert.equal(el('api-ops-discard').hidden,true);
 el('api-ops-close').click();el('api-ops-discard-confirm').click();assert.equal(el('api-ops-dialog').open,false);
});

test('navigation guard preserves edits until the user explicitly discards them',async t=>{
 const {w,el}=fixture(t);await w.ApiOperationsView.refresh();
 w.document.querySelector('[data-ops-limits="alice"]').click();
 assert.equal(w.document.activeElement.name,'token_limit');
 el('api-ops-form').elements.amount_limit.value='12';el('api-ops-form').dispatchEvent(new w.Event('input',{bubbles:true}));
 let decided=false;const stay=w.ApiOperationsView.canLeave().then(value=>{decided=true;return value;});
 await tick();assert.equal(decided,false);assert.equal(el('api-ops-discard').hidden,false);
 el('api-ops-keep').click();assert.equal(await stay,false);assert.equal(el('api-ops-form').elements.amount_limit.value,'12');
 const leave=w.ApiOperationsView.canLeave();el('api-ops-discard-confirm').click();assert.equal(await leave,true);
 assert.equal(el('api-ops-dialog').open,false);
});

test('save freezes fields and a failed refresh reports that the write already succeeded',async t=>{
 const {w,el,submit}=fixture(t);await w.ApiOperationsView.refresh();
 w.document.querySelector('[data-ops-limits="alice"]').click();
 const previous=w.fetch;let finish;
 w.fetch=async(url,options={})=>options.method==='PUT'?new Promise(resolve=>{finish=()=>resolve({ok:true,json:async()=>({ok:true})});}):{ok:false,json:async()=>({detail:'刷新失败'})};
 submit();assert.equal(el('api-ops-body').inert,true);assert.equal(el('api-ops-save').disabled,true);
 assert.equal(w.ApiOperationsView.canLeave(),false);
 finish();await tick();await tick();
 assert.equal(el('api-ops-dialog').open,false);assert.match(el('api-ops-feedback').textContent,/已保存，但页面刷新未完成/);
 assert.equal(el('api-ops-save').disabled,false);w.fetch=previous;
});

test('quote state and keyword remain after confirmation',async t=>{
 const {w,el}=fixture(t);await w.ApiOperationsView.refresh();
 w.document.querySelector('[data-ops-prices="account"]').click();await tick();
 el('api-ops-price-state').value='current';el('api-ops-price-state').dispatchEvent(new w.Event('change'));
 assert.match(el('api-ops-price-list').textContent,/暂无匹配报价/);
 el('api-ops-price-state').value='pending';el('api-ops-price-state').dispatchEvent(new w.Event('change'));
 el('api-ops-price-search').value='test-model';el('api-ops-price-search').dispatchEvent(new w.Event('input'));
 w.document.querySelector('[data-ops-confirm="price"]').click();await tick();await tick();
 assert.equal(el('api-ops-price-state').value,'pending');assert.equal(el('api-ops-price-search').value,'test-model');
});

test('model quotes merge identical channel prices and show complete scheduled tiers',t=>{
 const {w}=fixture(t,false),tier={mode:'token',tiers:[{max_input_tokens:32000,rates:{input:'1',output:'2'}},{max_input_tokens:null,rates:{input:'4',output:'8',cache_read:'0.1'}}]};
 const row={price_id:'same-price',supplier:'服务商',model:'model',source:'official',rule:tier};
 const schedule={mode:'scheduled',timezone:'Asia/Shanghai',periods:[{weekdays:[1,2,3,4,5,6,7],start_minute:540,end_minute:720,rule:tier}],default:{mode:'request',request_price:'0.2'}};
 const host=w.document.createElement('div');host.innerHTML=w.ApiOperationsView.modelPrices([row,row,{...row,price_id:'scheduled-price',rule:schedule}]);
 assert.equal(host.querySelectorAll('article').length,2);assert.match(host.textContent,/适用 2 条渠道/);
 assert.match(host.textContent,/输入 > 32,000/);assert.match(host.textContent,/09:00–12:00/);
 assert.match(host.textContent,/其余时段/);assert.match(host.textContent,/¥0.2 \/ 次/);
 assert.match(host.textContent,/缓存读取/);assert.ok(host.querySelector('table'));
});
