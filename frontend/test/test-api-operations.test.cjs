const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {JSDOM}=require('jsdom');
const read=name=>fs.readFileSync(path.resolve(__dirname,'../../mailapi_shared/static',name),'utf8');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function fixture(t,admin=true,handler){
 const dom=new JSDOM(read('test-features.html'),{url:'http://localhost/test-features#view-api2api',runScripts:'outside-only'});t.after(()=>dom.window.close());
 const w=dom.window,el=id=>w.document.getElementById(id),calls=[];
 for(const d of w.document.querySelectorAll('dialog')){d.showModal=()=>d.setAttribute('open','');d.close=()=>{d.removeAttribute('open');d.dispatchEvent(new w.Event('close'));};}
 const limit={token_limit:null,amount_limit:null,revision:0};
 const usage={month:'2026-12',monthly:{tokens:40,amount:'0.00023',unpriced:1},lifetime:{tokens:40,amount:'0.00023',unpriced:1},active:0,pending:0,limits:limit};
 const overview={suppliers:[{id:'supplier',name:'测试服务商',kind:'manual',enabled:true,revision:1}],accounts:[{id:'account',supplier_id:'supplier',name:'实验采购',billing_group:'standard',sync_enabled:false,revision:1}],bindings:[],channels:[{id:1,name:'上游渠道',base_url:'https://example.com',models:'test-model',type:1,status:1,revision:'channel-v1'}],metering:{enabled:true,revision:1},presets:{manual:{name:'其他服务商',website:''},qiqi:{name:'七七 AI',website:'https://api.key77qiqi.xyz'}}};
 const station={id:'supplier',name:'测试服务商',kind:'manual',base_url:'https://example.com/v1',revision:1,keys:[{id:'up-key',name:'Key 1',enabled:true,has_saved_key:true}],models:[{id:'model',name:'test-model',upstream_model:'test-model',base_url:'https://example.com/v1',type:1,key_ids:['up-key'],enabled:true,price:{rule:{mode:'token',tiers:[{max_input_tokens:null,rates:{input:'1',output:'2'}}]},source:'manual'}}],errors:[],quote_account:{id:'account'}};
 w.fetch=async(url,options={})=>{
  calls.push([url,options]);let body;
  const custom=await handler?.(url,options);if(custom!==undefined)return custom.ok===false?custom:{ok:true,json:async()=>custom};
  if(options.method&&options.method!=='GET')body={ok:true};
  else if(url==='/api/admin/api2api/operations')body=overview;
  else if(url.endsWith('/operations/stations'))body={items:[station]};
  else if(url.endsWith('/operations/users'))body={items:[{id:'alice',username:'Alice',note:'实验组',usage}]};
  else if(url.includes('/prices'))body={items:[{id:'price',model:'test-model',approved:false,current:false,rule:{mode:'token',tiers:[{max_input_tokens:null,rates:{input:'1',output:'2'}}]},source:'official-page',observed_at:'2026-12-02T00:00:00Z'}],quotes:[{model:'test-model',raw:{script:'<script>doNotRun()</script>'}}]};
  else body={settings:{enabled:true,revision:1},summary:usage,records:{items:[],page:1,page_size:20,total:0}};
  return {ok:true,json:async()=>body};
 };
 w.eval(read('item-interactions.js'));
 w.eval(read('test-api-station-import.js')+'\n'+read('test-api-stations.js')+'\n'+read('test-api-operations.js'));w.ApiOperationsView.start(admin);
 const submit=()=>el('api-ops-form').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));
 return {w,el,calls,submit,overview,station};
}

test('switching languages translates limits and controls but preserves station and key names',async t=>{
 const {w,el,station}=fixture(t);
 w.requestAnimationFrame=callback=>setImmediate(()=>{if(w.document)callback();});
 station.name='恢复码';station.keys[0].name='保存';
 await w.ApiOperationsView.refresh();
 w.document.querySelector('[data-station-open]').click();
 w.eval(read('test-i18n-en.js'));w.eval(read('test-i18n.js'));
 await w.SiteLanguage.set('en');
 assert.equal(el('api-station-heading').textContent,'恢复码');
 assert.equal(w.document.querySelector('[data-station-key]').textContent,'保存');
 assert.doesNotMatch(el('api-ops-summary').textContent+el('api-ops-lifetime').textContent,/\p{Script=Han}/u);
 assert.match(el('api-ops-summary').textContent,/¥0.00023/);
 await w.SiteLanguage.set('zh-CN');
 assert.match(el('api-ops-summary').textContent,/本月 Token/);
});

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
 w.document.querySelector('[data-station-open="supplier"]').click();w.document.querySelector('[data-station-quotes]').click();await tick();
 assert.match(el('api-ops-body').textContent,/待确认/);assert.equal(el('api-ops-body').querySelector('script'),null);
 w.document.querySelector('[data-ops-manual="price"]').click();const f=el('api-ops-form');
 assert.equal(f.elements.input.value,'1');assert.equal(f.elements.output.value,'2');
 f.elements.cache_read.value='0.1';submit();await tick();
 const call=calls.find(([url,o])=>url.endsWith('/account/prices')&&o.method==='POST');
 assert.deepEqual(JSON.parse(call[1].body).rule,{mode:'token',tiers:[{max_input_tokens:null,rates:{input:'1',output:'2',cache_read:'0.1'}}]});
});

test('unsaved edits require an explicit discard and channel editing never exposes old keys',async t=>{
 const {w,el}=fixture(t);await w.ApiOperationsView.refresh();
 w.document.querySelector('[data-station-open="supplier"]').click();w.document.querySelector('[data-station-key="up-key"]').click();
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
 w.document.querySelector('[data-station-open="supplier"]').click();w.document.querySelector('[data-station-quotes]').click();await tick();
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

test('station cards lead directly to keys and models without purchase account controls',async t=>{
 const {w,el}=fixture(t);await w.ApiOperationsView.refresh();
 assert.ok(w.document.querySelector('[data-station-open="supplier"]'));
 assert.equal(w.document.querySelector('[data-ops-account]'),null);assert.equal(w.document.querySelector('[data-ops-binding]'),null);
 w.document.querySelector('[data-station-open="supplier"]').click();
 assert.equal(el('api-station-list').hidden,true);assert.equal(el('api-station-detail').hidden,false);
 assert.equal(el('api-station-heading').textContent,'测试服务商');
 assert.match(el('api-station-detail').textContent,/Key 1/);assert.match(el('api-station-detail').textContent,/test-model/);
 w.document.querySelector('[data-station-back]').click();assert.equal(el('api-station-list').hidden,false);
});

test('a station form needs only a name and optional default URL',async t=>{
 const {w,el,calls,submit}=fixture(t);await w.ApiOperationsView.refresh();el('api-station-add').click();
 const form=el('api-ops-form');assert.equal(form.elements.kind,undefined);assert.equal(form.elements.supplier_id,undefined);
 form.elements.name.value='新中转站';form.elements.base_url.value='https://relay.example/v1';submit();await tick();await tick();
 const call=calls.find(([url,o])=>url.endsWith('/operations/stations')&&o.method==='POST');
 const body=JSON.parse(call[1].body);assert.equal(body.name,'新中转站');assert.equal(body.base_url,'https://relay.example/v1');assert.match(body.request_id,/^[a-f0-9]{32}$/);
});

test('adding an upstream key selects models and never asks for manual binding',async t=>{
 const {w,el,calls,submit}=fixture(t);await w.ApiOperationsView.refresh();w.document.querySelector('[data-station-open="supplier"]').click();w.document.querySelector('[data-station-new-key]').click();
 const form=el('api-ops-form');form.elements.name.value='Agent Key';form.elements.api_key.value='synthetic-upstream-secret';
 assert.equal(form.querySelector('[name="station-model"]').checked,true);submit();await tick();await tick();
 const call=calls.find(([url,o])=>url.endsWith('/supplier/keys')&&o.method==='POST');const body=JSON.parse(call[1].body);
 assert.equal(body.api_key,'synthetic-upstream-secret');assert.deepEqual(body.model_ids,['model']);assert.equal(body.revision,1);
 assert.ok(calls.every(([url])=>!url.endsWith('/binding')));assert.ok(!w.document.body.textContent.includes('synthetic-upstream-secret'));
});

test('closing discovery resets the next editor save button and permits keys without an sk prefix',async t=>{
 const {w,el,calls}=fixture(t);await w.ApiOperationsView.refresh();w.document.querySelector('[data-station-open="supplier"]').click();
 w.document.querySelector('[data-station-import]').click();assert.equal(el('api-ops-save').disabled,true);
 el('api-ops-close').click();assert.equal(el('api-ops-dialog').open,false);
 w.document.querySelector('[data-station-new-key]').click();
 const form=el('api-ops-form');form.elements.name.value='AutoDL Key';form.elements.api_key.value='synthetic-autodl-token-1234567890';
 assert.equal(form.checkValidity(),true);assert.equal(el('api-ops-save').disabled,false);
 el('api-ops-save').click();await tick();await tick();
 const call=calls.find(([url,o])=>url.endsWith('/supplier/keys')&&o.method==='POST');assert.ok(call);
 assert.equal(JSON.parse(call[1].body).api_key,'synthetic-autodl-token-1234567890');assert.equal(el('api-ops-dialog').open,false);
});

test('a model form combines endpoint name key selection and human-readable prices',async t=>{
 const {w,el,calls,submit}=fixture(t);await w.ApiOperationsView.refresh();w.document.querySelector('[data-station-open="supplier"]').click();w.document.querySelector('[data-station-model="model"]').click();
 const form=el('api-ops-form');form.elements.upstream_model.value='upstream-model';form.elements.base_url.value='https://other.example/api/v1';form.elements.input.value='0.5';form.elements.output.value='2.5';
 submit();await tick();await tick();const call=calls.find(([url,o])=>url.endsWith('/supplier/models/model')&&o.method==='PUT');const body=JSON.parse(call[1].body);
 assert.equal(body.upstream_model,'upstream-model');assert.equal(body.base_url,'https://other.example/api/v1');assert.deepEqual(body.key_ids,['up-key']);
 assert.deepEqual(body.rule.tiers[0].rates,{input:'0.5',output:'2.5'});assert.equal(body.type,1);
});

test('upstream key and model card bodies open their editors while power remains independent',async t=>{
 const {w,el,calls}=fixture(t);await w.ApiOperationsView.refresh();w.document.querySelector('[data-station-open="supplier"]').click();
 el('api2api-admin').hidden=false;
 const key=w.document.querySelector('.api-station-key-row');
 key.querySelector('.api-station-secret').click();assert.equal(el('api-ops-title').textContent,'编辑上游 API Key');assert.equal(el('api-ops-dialog').open,true);
 assert.equal(key.querySelectorAll('[data-station-key]').length,1);assert.equal(key.querySelector('[data-station-key]').textContent,'Key 1');
 el('api-ops-close').click();assert.equal(el('api-ops-dialog').open,false);
 const before=calls.length;key.querySelector('[data-station-key-toggle]').click();await tick();await tick();
 assert.equal(el('api-ops-dialog').open,false);assert.ok(calls.slice(before).some(([url,o])=>url.endsWith('/keys/up-key')&&o.method==='PUT'));
 const model=w.document.querySelector('.api-station-model-card');model.querySelector('dd').click();
 assert.equal(el('api-ops-dialog').open,true);assert.equal(el('api-ops-title').textContent,'编辑模型与计价');
 assert.equal(model.querySelectorAll('[data-station-model]').length,1);
});

const importedModel=(index,extra={})=>({name:'model-'+index,upstream_model:'model-'+index,base_url:'https://example.com/v1',type:1,key_ids:['up-key'],state:'new',supported:true,source:'公开目录',rule:null,existing_id:null,...extra});

test('batch import requires preview and selection, keeps choices across search and submits only selected fields',async t=>{
 const data={items:Array.from({length:45},(_,index)=>importedModel(index)),revision:1,warnings:[]};
 const {w,el,calls,submit}=fixture(t,true,async url=>url.endsWith('/discover')?data:undefined);
 await w.ApiOperationsView.refresh();w.document.querySelector('[data-station-open="supplier"]').click();w.document.querySelector('[data-station-import]').click();
 assert.equal(el('api-ops-save').disabled,true);assert.equal(calls.some(([url])=>url.endsWith('/discover')),false);
 assert.equal(el('api-ops-form').checkValidity(),true,[...el('api-ops-form').querySelectorAll(':invalid')].map(node=>[node.name,node.value,node.validationMessage]).join(' '));
 w.document.querySelector('[data-import-fetch]').click();await tick();await tick();
 assert.equal(el('api-import-preview').children.length,30,el('api-ops-status').textContent);assert.equal(el('api-ops-save').disabled,true);
 w.document.querySelector('[data-import-select="0"]').click();
 assert.equal(w.document.activeElement.dataset.importSelect,'0');
 el('api-import-search').value='model-44';el('api-import-search').dispatchEvent(new w.Event('input',{bubbles:true}));
 w.document.querySelector('[data-import-select="44"]').click();
 assert.match(el('api-import-count').textContent,/已选择 2/);assert.equal(el('api-ops-save').disabled,false);
 submit();await tick();await tick();
 const call=calls.find(([url,o])=>url.endsWith('/models/batch')&&o.method==='POST'),body=JSON.parse(call[1].body);
 assert.deepEqual(body.models.map(row=>row.upstream_model),['model-0','model-44']);assert.equal(body.accept_prices,false);
 assert.equal(body.models[0].state,undefined);assert.deepEqual(body.key_ids,['up-key']);assert.equal(el('api-ops-dialog').open,false);
});

test('existing connection changes require opt-in, unknown protocols cannot be selected and metadata is escaped',async t=>{
 const data={items:[importedModel(0,{state:'changed',existing_id:'model',existing_base_url:'https://old.example/v1'}),
   importedModel(1,{supported:false,note:'专用接口'}),importedModel(2,{name:'<img src=x onerror=alert(1)>',upstream_model:'<img src=x onerror=alert(1)>',source:'<script>bad()</script>',rule:{mode:'request',request_price:'0.1'}})],revision:1,warnings:['目录未验证调用权限']};
 const {w,el,calls,submit}=fixture(t,true,async url=>url.endsWith('/discover')?data:undefined);
 await w.ApiOperationsView.refresh();w.document.querySelector('[data-station-open="supplier"]').click();w.document.querySelector('[data-station-import]').click();
 w.document.querySelector('[data-import-fetch]').click();await tick();await tick();
 assert.equal(el('api-import-preview').querySelector('img,script'),null);assert.equal(w.document.querySelector('[data-import-select="1"]').disabled,true);
 assert.equal(w.document.querySelector('[data-import-replace="0"]').checked,false);assert.match(el('api-import-warnings').textContent,/目录未验证/);
 w.document.querySelector('[data-import-select="0"]').click();w.document.querySelector('[data-import-replace="0"]').click();
 submit();await tick();await tick();
 const body=JSON.parse(calls.find(([url])=>url.endsWith('/models/batch'))[1].body);
 assert.equal(body.models[0].update_existing,true);assert.equal(body.models[0].existing_id,'model');
});

test('connection edits invalidate previews, paste is sent only for parsing and closing protects edits',async t=>{
 const {w,el,calls}=fixture(t,true,async url=>url.endsWith('/discover')?{items:[importedModel(0)],revision:1,warnings:[]}:undefined);
 await w.ApiOperationsView.refresh();w.document.querySelector('[data-station-open="supplier"]').click();w.document.querySelector('[data-station-import]').click();
 const form=el('api-ops-form');form.elements.import_content.value='one\ntwo';form.elements.import_content.dispatchEvent(new w.Event('input',{bubbles:true}));
 w.document.querySelector('[data-import-fetch]').click();await tick();await tick();
 assert.equal(JSON.parse(calls.find(([url])=>url.endsWith('/discover'))[1].body).content,'one\ntwo');
 w.document.querySelector('[data-import-select="0"]').click();assert.equal(el('api-ops-save').disabled,false);
 form.elements.import_base.value='https://changed.example/v1';form.elements.import_base.dispatchEvent(new w.Event('input',{bubbles:true}));
 assert.equal(el('api-ops-save').disabled,true);assert.match(el('api-ops-status').textContent,/重新获取/);
 el('api-ops-close').click();assert.equal(el('api-ops-dialog').open,true);assert.equal(el('api-ops-discard').hidden,false);
 el('api-ops-discard-confirm').click();assert.equal(el('api-ops-dialog').open,false);assert.equal(el('api-ops-body').textContent,'');
});

test('closed import dialogs ignore late directory responses and permit a fresh fetch',async t=>{
 let finish;const {w,el}=fixture(t,true,async url=>url.endsWith('/discover')?new Promise(resolve=>{finish=resolve;}):undefined);
 await w.ApiOperationsView.refresh();w.document.querySelector('[data-station-open="supplier"]').click();w.document.querySelector('[data-station-import]').click();
 w.document.querySelector('[data-import-fetch]').click();await tick();el('api-ops-close').click();assert.equal(el('api-ops-dialog').open,false);
 finish({items:[importedModel(0)],revision:1});await tick();await tick();
 assert.equal(el('api-ops-body').textContent,'');assert.equal(el('api-ops-dialog').open,false);
 w.document.querySelector('[data-station-import]').click();assert.equal(w.document.querySelector('[data-import-fetch]').disabled,false);assert.equal(el('api-ops-save').disabled,true);
});

test('bulk key paste is masked and cleared after saving without browser storage',async t=>{
 const {w,el,calls,submit}=fixture(t);await w.ApiOperationsView.refresh();w.document.querySelector('[data-station-open="supplier"]').click();w.document.querySelector('[data-station-bulk-keys]').click();
 const input=el('api-ops-form').elements.batch_keys;assert.ok(input.classList.contains('api-import-secrets'));
 assert.equal(el('api-ops-form').elements.batch_existing_models.checked,false);el('api-ops-form').elements.batch_existing_models.click();
 input.value='synthetic-key-A\nsynthetic-key-B\n';submit();await tick();await tick();
 const body=JSON.parse(calls.find(([url])=>url.endsWith('/keys/batch'))[1].body);
 assert.deepEqual(body.keys.map(row=>row.api_key),['synthetic-key-A','synthetic-key-B']);assert.deepEqual(body.model_ids,['model']);
 assert.equal(el('api-ops-body').textContent,'');assert.equal(w.localStorage.length,0);assert.equal(w.sessionStorage.length,0);
});
