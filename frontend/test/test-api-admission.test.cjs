const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {JSDOM}=require('jsdom');
const dir=path.resolve(__dirname,'../../mailapi_shared/static');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const fixture=()=>({revision:3,config:{enabled:true,user_limit:4,user_limits:{a:2},queue_limit:64,user_queue_limit:4,wait_ms:5000,pools:[{id:'one',name:'<script>pool</script>',limit:8,channels:[1,2]}]},active:2,waiting:1,users:[{id:'a',username:'<img src=x>',active:2,waiting:1,limit:2}],pools:{one:{active:2,waiting:1}},counters:{timeouts:3}});
function setup(t,handler){
  const dom=new JSDOM(fs.readFileSync(path.join(dir,'test-features.html'),'utf8'),{url:'http://localhost/test-features#view-api2api',runScripts:'outside-only',pretendToBeVisual:true});
  t.after(()=>dom.window.close());const w=dom.window,el=id=>w.document.getElementById(id),calls=[];
  for(const dialog of w.document.querySelectorAll('dialog')){dialog.showModal=()=>dialog.setAttribute('open','');dialog.close=()=>{dialog.removeAttribute('open');dialog.dispatchEvent(new w.Event('close'));};}
  w.fetch=async(url,options={})=>{
    calls.push({url,...options});const result=await handler?.(url,options);
    return result?.ok===false?result:{ok:true,json:async()=>result||(url.endsWith('channels')?{items:[{id:1,name:'Main'},{id:2,name:'Backup'},{id:3,name:'Independent'}]}:fixture())};
  };
  w.eval(fs.readFileSync(path.join(dir,'test-api-admission.js'),'utf8'));
  const start=async()=>{w.ApiAdmissionView.start(true);w.ApiAdmissionView.activate('settings');await tick();};
  return {w,el,calls,start};
}
test('concurrency management is lazy and never fetched by normal users',async t=>{
  const {w,calls,start,el}=setup(t);w.ApiAdmissionView.start(false);w.ApiAdmissionView.activate('settings');await tick();assert.equal(calls.length,0);
  await start();assert.equal(el('api-admission-active').textContent,'2');assert.equal(el('api-admission-waiting').textContent,'1');
  assert.equal(el('api-admission-pool-rows').querySelector('script'),null);assert.match(el('api-admission-pool-rows').textContent,/<script>pool<\/script>/);
});
test('administrator edits limits and channel pools using local user IDs and a revision',async t=>{
  const {w,el,calls,start}=setup(t);await start();el('api-admission-edit').click();assert.equal(el('api-admission-dialog').open,true);
  el('api-admission-user-limit').value='6';el('api-admission-wait').value='3.5';el('api-admission-form').querySelector('[data-admission-user]').value='3';
  el('api-admission-form').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));await tick();
  const payload=JSON.parse(calls.find(call=>call.method==='PUT').body);
  assert.equal(payload.expected_revision,3);assert.equal(payload.config.user_limit,6);assert.equal(payload.config.wait_ms,3500);assert.deepEqual(payload.config.user_limits,{a:3});assert.deepEqual(payload.config.pools[0].channels,[1,2]);
  assert.equal(el('api-admission-dialog').open,false);assert.match(el('api-admission-feedback').textContent,/已保存/);
});
test('zero concurrency caps are displayed and saved as unlimited, not inherited',async t=>{
  const current=fixture();current.config.user_limit=0;current.config.user_limits={a:0};
  const {w,el,calls,start}=setup(t,(url,opt)=>url.endsWith('admission')?current:undefined);
  await start();assert.equal(el('api-admission-default').textContent,'不限制');el('api-admission-edit').click();
  assert.equal(el('api-admission-user-limit').min,'0');assert.equal(el('api-admission-user-limit').value,'0');
  const override=el('api-admission-form').querySelector('[data-admission-user]');assert.equal(override.min,'0');assert.equal(override.value,'0');
  el('api-admission-form').dispatchEvent(new w.Event('submit',{cancelable:true}));await tick();
  const cfg=JSON.parse(calls.find(call=>call.method==='PUT').body).config;assert.equal(cfg.user_limit,0);assert.deepEqual(cfg.user_limits,{a:0});
});
test('the no-cap status and candidate queue heading have English translations',async t=>{
  const current=fixture();current.config.user_limit=0;
  const {w,el,start}=setup(t,url=>url.endsWith('admission')?current:undefined);
  w.eval(fs.readFileSync(path.join(dir,'test-i18n-en.js'),'utf8'));
  w.SiteLanguage={t:value=>w.MILVLG_EN[value]||value};await start();
  assert.equal(el('api-admission-default').textContent,'No fixed cap');assert.equal(w.SiteLanguage.t('候选排队'),'Eligible queue');
});
test('a channel cannot be assigned to two pools and empty pools cannot be submitted',async t=>{
  const {w,el,calls,start}=setup(t);await start();el('api-admission-edit').click();el('api-admission-add-pool').click();
  const added=el('api-admission-pool-editors').lastElementChild;
  assert.equal(added.querySelector('[data-pool-channel="1"]').disabled,true);
  added.querySelector('[data-pool-name]').value='Other';
  el('api-admission-form').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));await tick();
  assert.equal(calls.filter(call=>call.method==='PUT').length,0);assert.match(el('api-admission-save-feedback').textContent,/至少选择一个/);
  added.querySelector('button').click();assert.equal(el('api-admission-pool-editors').children.length,1);
});
test('unsaved edits require an in-page discard choice and failed saves retain fields',async t=>{
  const {w,el,start}=setup(t,(url,opt)=>opt.method==='PUT'?{ok:false,json:async()=>({detail:'配置已变化'})}:undefined);
  await start();el('api-admission-edit').click();el('api-admission-user-limit').value='7';el('api-admission-close').click();
  assert.equal(el('api-admission-dialog').open,true);assert.equal(el('api-admission-discard').hidden,false);
  el('api-admission-keep').click();el('api-admission-form').dispatchEvent(new w.Event('submit',{cancelable:true}));await tick();
  assert.equal(el('api-admission-dialog').open,true);assert.equal(el('api-admission-user-limit').value,'7');assert.match(el('api-admission-save-feedback').textContent,/配置已变化/);
  el('api-admission-close').click();el('api-admission-discard-confirm').click();assert.equal(el('api-admission-dialog').open,false);
});
test('failed refresh clears stale current counts and recovery stays within this card',async t=>{
  let failed=false;const {w,el,start}=setup(t,()=>failed?{ok:false,json:async()=>({detail:'暂时不可用'})}:undefined);
  await start();failed=true;await w.ApiAdmissionView.refresh(true);
  assert.equal(el('api-admission-state').hidden,true);assert.equal(el('api-admission-edit').disabled,true);assert.match(el('api-admission-feedback').textContent,/暂时不可用/);
  failed=false;await w.ApiAdmissionView.refresh(true);assert.equal(el('api-admission-state').hidden,false);
  assert.equal(el('api-metric-requests').textContent,'—');
});
test('leaving settings or losing the administrator role prevents late data and closes editors',async t=>{
  const {w,el,calls,start}=setup(t);await start();el('api-admission-edit').click();w.ApiAdmissionView.start(false);
  assert.equal(el('api-admission-dialog').open,false);assert.equal(el('api-admission-state').hidden,true);
  const count=calls.length;await w.ApiAdmissionView.refresh(true);assert.equal(calls.length,count);
  assert.ok(el('api-admission-refresh').title&&el('api-admission-close').getAttribute('aria-label'));
});
