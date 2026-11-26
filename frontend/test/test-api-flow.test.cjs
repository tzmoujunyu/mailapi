const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {JSDOM}=require('jsdom');
const assets=path.resolve(__dirname,'../../mailapi_shared/static');
const read=name=>fs.readFileSync(path.join(assets,name),'utf8');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function fixture(){
  return {nodes:[
    {id:'p1',kind:'provider',label:'Relay A'}, {id:'p2',kind:'provider',label:'Relay B'},
    {id:'u1',kind:'upstream_key',label:'Upstream A',detail:'Channel #1'}, {id:'u2',kind:'upstream_key',label:'Upstream B',detail:'Channel #2'},
    {id:'k1',kind:'user_key',label:'<img src=x onerror=alert(1)>',detail:'sk-prefix…'}, {id:'k2',kind:'user_key',label:'Research',detail:'sk-other…',revoked:true},
    {id:'a',kind:'user',label:'Anna'}, {id:'b',kind:'user',label:'Ben'}],
    paths:[{nodes:['p1','u1','k1','a'],requests:3,tokens:90}, {nodes:['p2','u2','k1','a'],requests:2,tokens:20}, {nodes:['p2','u2','k2','b'],requests:1,tokens:40}],
    totals:{requests:6,tokens:150},generated_at:1795640400,limitations:[],period:'7d'};
}
function setup(t,data=fixture(),handler){
  const dom=new JSDOM(read('test-features.html'),{url:'http://localhost/test-features#view-api2api',runScripts:'outside-only',pretendToBeVisual:true});
  t.after(()=>dom.window.close());
  const w=dom.window,el=id=>w.document.getElementById(id),calls=[];
  for(const dialog of w.document.querySelectorAll('dialog')){
    dialog.showModal=()=>dialog.setAttribute('open','');
    dialog.close=()=>{dialog.removeAttribute('open');dialog.dispatchEvent(new w.Event('close'));};
  }
  w.fetch=async(url,options={})=>{
    calls.push([url,options]);const response=await handler?.(url,options);
    return response?.ok===false?response:{ok:true,json:async()=>response||data};
  };
  w.eval(read('vendor/sankey/sankey.js'));
  w.eval(read('test-api-flow.js'));w.ApiFlowView.start();
  return {w,el,calls,load:()=>w.ApiFlowView.refresh()};
}

test('shared flow renders all four stages with real volume and no executable labels',async t=>{
  const {el,calls,load}=setup(t);await load();
  const svg=el('api-flow-svg');
  assert.equal(svg.hasAttribute('hidden'),false);
  assert.equal(svg.querySelectorAll('[data-flow-node]').length,8);
  assert.equal(svg.querySelectorAll('[data-flow-edge]').length,7);
  assert.equal(svg.querySelectorAll('.flow-stage').length,4);
  assert.equal(svg.querySelector('img,script'),null);
  assert.match(el('api-flow-summary').textContent,/6.*150/);
  assert.ok(svg.textContent.includes('Anna')&&svg.textContent.includes('Ben'));
  assert.ok(calls.every(([url])=>url.startsWith('/api/api2api/flow?')));
  assert.ok(!svg.innerHTML.includes('NaN')&&!svg.innerHTML.includes('Infinity'));
});

test('metric switching recomputes ribbon widths locally and tooltips show unambiguous totals',async t=>{
  const {w,el,calls,load}=setup(t);await load();
  const edge=()=>el('api-flow-svg').querySelector('[data-flow-edge="p1|u1"]');
  const oldWidth=edge().getAttribute('stroke-width');
  edge().dispatchEvent(new w.MouseEvent('pointerenter',{clientX:50,clientY:70}));
  assert.equal(el('api-flow-tooltip').hidden,false);
  assert.match(el('api-flow-tooltip').textContent,/Relay A → Upstream A/);
  assert.match(el('api-flow-tooltip').textContent,/50\.0%/);
  w.document.querySelector('[data-flow-metric="tokens"]').click();
  assert.notEqual(edge().getAttribute('stroke-width'),oldWidth);
  edge().dispatchEvent(new w.MouseEvent('pointerenter',{clientX:50,clientY:70}));
  assert.match(el('api-flow-tooltip').textContent,/60\.0%/);
  assert.equal(calls.length,1);
});

test('node focus highlights complete paths without revealing another branch',async t=>{
  const {w,el,load}=setup(t);await load();
  const node=el('api-flow-svg').querySelector('[data-flow-node="p1"]');
  node.dispatchEvent(new w.Event('focus'));
  assert.equal(el('api-flow-svg').querySelectorAll('.flow-link.is-highlighted').length,3);
  node.dispatchEvent(new w.MouseEvent('click',{bubbles:true}));node.dispatchEvent(new w.Event('pointerleave'));
  assert.equal(el('api-flow-clear').hidden,false);
  assert.ok(el('api-flow-svg').querySelector('[data-flow-node="b"]').classList.contains('is-muted'));
  el('api-flow-clear').click();assert.equal(el('api-flow-svg').querySelectorAll('.is-muted').length,0);
  const key=el('api-flow-svg').querySelector('[data-flow-node="k1"]');key.dispatchEvent(new w.Event('focus'));
  assert.equal(el('api-flow-tooltip').querySelector('img'),null);
  assert.ok(el('api-flow-tooltip').textContent.includes('<img src=x onerror=alert(1)>'));
});

test('expanded view reuses the same chart and supports zoom reset and return focus',async t=>{
  const {w,el,load}=setup(t);await load();const content=el('api-flow-content');
  el('api-flow-expand').click();
  assert.equal(el('api-flow-dialog').open,true);assert.equal(content.parentElement,el('api-flow-dialog-body'));
  assert.equal(w.document.querySelectorAll('#api-flow-content').length,1);
  el('api-flow-zoom-in').click();assert.equal(el('api-flow-scale').textContent,'125%');
  el('api-flow-fit').click();assert.equal(el('api-flow-scale').textContent,'100%');
  el('api-flow-svg').dispatchEvent(new w.KeyboardEvent('keydown',{key:'+'}));assert.equal(el('api-flow-scale').textContent,'125%');
  el('api-flow-close').click();assert.equal(content.parentElement,el('api-flow-inline'));
  assert.equal(w.document.activeElement,el('api-flow-expand'));
  for(const button of el('api-flow-card').querySelectorAll('.api-icon-button'))assert.ok(button.title&&button.getAttribute('aria-label'));
});

test('pointer capture begins only after a drag so node clicks remain targetable',async t=>{
  const {w,el,load}=setup(t);await load();const svg=el('api-flow-svg');
  let captures=0;svg.setPointerCapture=()=>{captures++;};
  const node=svg.querySelector('[data-flow-node="p1"]');
  const pointer=(target,type,x,y)=>target.dispatchEvent(new w.MouseEvent(type,{bubbles:true,button:0,clientX:x,clientY:y}));
  pointer(node,'pointerdown',80,80);pointer(node,'pointermove',81,81);
  assert.equal(captures,0);
  pointer(node,'pointerup',81,81);node.dispatchEvent(new w.MouseEvent('click',{bubbles:true}));
  assert.equal(el('api-flow-clear').hidden,false);
  const transform=svg.querySelector('g').getAttribute('transform');
  pointer(svg,'pointerdown',80,80);pointer(svg,'pointermove',120,110);
  assert.equal(captures,1);assert.notEqual(svg.querySelector('g').getAttribute('transform'),transform);
  pointer(svg,'pointerup',120,110);svg.dispatchEvent(new w.MouseEvent('click',{bubbles:true}));
  assert.equal(el('api-flow-clear').hidden,false);
});

test('late period responses cannot replace the selected time range',async t=>{
  let oldResolve;
  const first=fixture(),latest=fixture();latest.totals={requests:60,tokens:1500};latest.paths=latest.paths.map(row=>({...row,requests:row.requests*10,tokens:row.tokens*10}));
  const {w,el,calls,load}=setup(t,first,url=>url.includes('period=7d')?new Promise(resolve=>{oldResolve=resolve;}):latest);
  const previous=load();el('api-flow-period').value='24h';el('api-flow-period').dispatchEvent(new w.Event('change'));await tick();
  assert.match(el('api-flow-summary').textContent,/60.*1,500/);
  oldResolve(first);await previous;
  assert.match(el('api-flow-summary').textContent,/60.*1,500/);assert.equal(calls[0][1].signal.aborted,true);
});

test('errors clear stale graphs, remain isolated to the module and can recover',async t=>{
  let failed=false;
  const {el,load}=setup(t,fixture(),()=>failed?{ok:false,json:async()=>({detail:'网关暂时不可用'})}:fixture());
  await load();failed=true;el('api-flow-reload').click();await tick();
  assert.equal(el('api-flow-svg').hasAttribute('hidden'),true);assert.equal(el('api-flow-summary').textContent,'—');
  assert.equal(el('api-flow-empty').textContent,'网关暂时不可用');assert.equal(el('api-flow-reload').disabled,false);
  assert.equal(el('api-key-status').textContent,'');failed=false;el('api-flow-reload').click();await tick();
  assert.equal(el('api-flow-svg').hasAttribute('hidden'),false);
});

test('zero-token and empty data never invent a ribbon or a sample flow',async t=>{
  const value=fixture();value.totals.tokens=0;value.paths.forEach(row=>{row.tokens=0;});
  const {w,el,load}=setup(t,value);await load();w.document.querySelector('[data-flow-metric="tokens"]').click();
  assert.equal(el('api-flow-svg').hasAttribute('hidden'),true);assert.match(el('api-flow-empty').textContent,/没有 Token/);
  w.document.querySelector('[data-flow-metric="requests"]').click();assert.equal(el('api-flow-svg').hasAttribute('hidden'),false);
});

test('moving to another API tab cancels pending requests and closes the large viewer',async t=>{
  const {w,el,calls,load}=setup(t);await load();el('api-flow-expand').click();w.ApiFlowView.activate('keys');
  assert.equal(el('api-flow-dialog').open,false);assert.equal(el('api-flow-content').parentElement,el('api-flow-inline'));
  await w.ApiFlowView.refresh();assert.equal(calls.length,1);
});

test('language changes translate chart labels while preserving user supplied names',async t=>{
  const {w,el,load}=setup(t);await load();
  w.eval(read('test-i18n-en.js'));w.SiteLanguage={t:text=>w.MILVLG_EN[text]||text};
  w.document.documentElement.lang='en';w.document.dispatchEvent(new w.Event('site:language'));
  assert.equal(el('api-flow-svg').getAttribute('aria-label'),'Team API usage Sankey diagram');
  assert.equal(el('api-flow-svg').querySelectorAll('.flow-stage')[2].textContent,'User API key');
  assert.ok(el('api-flow-svg').textContent.includes('Anna'));
  for(const option of el('api-flow-period').options)assert.ok(option.hasAttribute('data-ui-text'));
});
