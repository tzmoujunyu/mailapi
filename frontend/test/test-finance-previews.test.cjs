const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {JSDOM}=require('jsdom');
const root=path.resolve(__dirname,'../../mailapi_shared/static');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const item={id:'app-1',files:[{kind:'invoice',original_name:'<img src=x>.pdf'}]};
function setup(t,handler){
  const dom=new JSDOM(fs.readFileSync(path.join(root,'test-features.html'),'utf8'),{url:'http://localhost/test-features#view-finance',runScripts:'outside-only',pretendToBeVisual:true});
  t.after(()=>dom.window.close());const w=dom.window,dialog=w.document.getElementById('fin-detail-dialog');
  w.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  w.HTMLDialogElement.prototype.close=function(){this.open=false;this.dispatchEvent(new w.Event('close'));};dialog.open=true;
  const host=w.document.createElement('section');host.id='fin-detail-previews';w.document.getElementById('fin-detail-content').append(host);
  const calls=[],viewers=[];w.matchMedia=()=>({matches:false});
  w.fetch=async(url,options)=>{calls.push([url,options]);return handler?handler(url,options):{ok:true,json:async()=>({pages:[1,2].map(page=>({src:'/preview?page='+page,thumbnail:'/thumb?page='+page,width:1000,height:700}))})};};
  let loads=0;w.PagePerformance={loadScript:async()=>{loads++;}};
  w.PhotoSwipe=class{constructor(options){this.options=options;this.listeners={};this.currSlide={toggleZoom:()=>{this.zoomed=!this.zoomed;}};viewers.push(this);}on(event,handler){this.listeners[event]=handler;}init(){this.open=true;}destroy(){this.open=false;this.listeners.destroy?.();}close(){this.destroy();}};
  w.eval(fs.readFileSync(path.join(root,'test-finance-previews.js'),'utf8'));
  return {w,dialog,host,calls,viewers,loads:()=>loads};
}
test('invoice thumbnails lazy-load the existing zoom viewer with all PDF pages and named controls',async t=>{
  const {w,dialog,host,viewers,loads,calls}=setup(t);await w.FinancePreviews.render(item,{id:'event-1'});
  assert.equal(calls[0][0],'/api/finance/applications/app-1/attachment-preview?kind=invoice&event_id=event-1');
  assert.equal(host.querySelectorAll('img').length,2);assert.equal(loads(),0);
  host.querySelectorAll('.fin-invoice-thumbnail')[1].click();await tick();await tick();
  assert.equal(loads(),1);assert.equal(viewers[0].options.index,1);assert.equal(viewers[0].options.dataSource.length,2);
  const layer=w.document.getElementById('fin-invoice-viewer');
  assert.equal(viewers[0].options.appendToEl,layer);assert.equal(dialog.contains(layer),false);assert.equal(layer.open,true);
  assert.equal(viewers[0].options.closeTitle,'关闭大图');assert.equal(viewers[0].options.initialZoomLevel,'fit');
  assert.equal(viewers[0].options.imageClickAction,'zoom');assert.equal(viewers[0].options.bgClickAction,'close');
  assert.equal(viewers[0].options.dataSource[1].src,'/preview?page=2');
  const cancel=new w.Event('cancel',{cancelable:true});layer.dispatchEvent(cancel);
  assert.equal(cancel.defaultPrevented,true);assert.equal(viewers[0].open,false);assert.equal(dialog.open,true);
  assert.equal(layer.open,false);
  host.querySelector('.fin-invoice-thumbnail').click();await tick();await tick();assert.equal(loads(),1);
  dialog.close();assert.equal(viewers[1].open,false);
  assert.equal(layer.open,false);
});
test('touching the image zooms while touching its background closes only the image layer',async t=>{
  const {w,dialog,host,viewers}=setup(t);await w.FinancePreviews.render(item);
  host.querySelector('.fin-invoice-thumbnail').click();await tick();await tick();
  const viewer=viewers[0],image=w.document.createElement('img');image.className='pswp__img';
  viewer.options.tapAction.call(viewer,{x:10,y:10},{target:image});
  assert.equal(viewer.zoomed,true);assert.equal(viewer.open,true);
  viewer.options.tapAction.call(viewer,{x:2,y:2},{target:w.document.createElement('div')});
  assert.equal(viewer.open,false);assert.equal(dialog.open,true);
  assert.equal(w.document.getElementById('fin-invoice-viewer').open,false);
});
test('a pending viewer cannot open after the application details are closed',async t=>{
  const {w,dialog,host,viewers}=setup(t);let ready;w.PagePerformance.loadScript=()=>new Promise(resolve=>{ready=resolve;});
  await w.FinancePreviews.render(item);host.querySelector('.fin-invoice-thumbnail').click();await tick();
  dialog.close();ready();await tick();await tick();
  assert.equal(viewers.length,0);assert.equal(w.document.getElementById('fin-invoice-viewer').open,false);
});
test('payment thumbnails stay separate from invoices and use the same full-screen zoom and close controls',async t=>{
  const {w,dialog,host,viewers,calls,loads}=setup(t,url=>({ok:true,json:async()=>({pages:[{src:url+'&page=1',thumbnail:url+'&page=1&thumbnail=true',width:1000,height:700}]})}));
  await w.FinancePreviews.render({...item,files:[...item.files,{kind:'payment'}]},{id:'event-2'});
  assert.equal(calls.length,2);assert.match(calls[1][0],/kind=payment&event_id=event-2$/);
  assert.deepEqual([...host.querySelectorAll('h4')].map(el=>el.textContent),['发票预览','支付记录预览']);
  const button=host.querySelector('[aria-label="放大支付记录 · 1 / 1"]');assert.ok(button);
  host.querySelector('#fin-preview-tab-payment').click();
  button.click();await tick();await tick();
  const viewer=viewers[0],layer=w.document.getElementById('fin-invoice-viewer');
  assert.equal(layer.getAttribute('aria-label'),'支付记录大图');assert.equal(viewer.options.dataSource[0].alt,'支付记录大图');
  assert.match(viewer.options.dataSource[0].src,/kind=payment/);assert.equal(viewer.options.initialZoomLevel,'fit');
  assert.equal(viewer.options.imageClickAction,'zoom');assert.equal(viewer.options.bgClickAction,'close');
  const image=w.document.createElement('img');image.className='pswp__img';
  viewer.options.tapAction.call(viewer,{x:10,y:10},{target:image});assert.equal(viewer.zoomed,true);
  viewer.options.tapAction.call(viewer,{x:2,y:2},{target:layer});assert.equal(layer.open,false);assert.equal(dialog.open,true);
  host.querySelector('.fin-invoice-thumbnail').click();await tick();await tick();assert.equal(loads(),1);
});
test('payment-only previews work and one failed attachment does not hide the other preview',async t=>{
  const {w,host,calls}=setup(t,url=>url.includes('kind=invoice')?{ok:false,json:async()=>({detail:'发票预览加载失败，请下载原文件查看'})}:{ok:true,json:async()=>({pages:[{src:'/payment',thumbnail:'/payment-thumb',width:480,height:200}]})});
  await w.FinancePreviews.render({id:'app-1',files:[{kind:'payment'}]});
  assert.equal(calls.length,1);assert.match(host.textContent,/支付记录预览/);assert.equal(host.querySelector('img').alt,'支付记录缩略图 · 1');
  host.replaceChildren();await w.FinancePreviews.render({...item,files:[...item.files,{kind:'payment'}]});
  assert.match(host.textContent,/发票预览加载失败/);assert.ok(host.querySelector('[aria-label="放大支付记录 · 1 / 1"]'));
});
test('attachment tabs support keyboard switching without reloading previews and reset for another application',async t=>{
  const {w,host,calls}=setup(t);
  await w.FinancePreviews.render({...item,files:[...item.files,{kind:'payment'}]});
  const invoice=host.querySelector('#fin-preview-tab-invoice'),payment=host.querySelector('#fin-preview-tab-payment');
  assert.equal(invoice.getAttribute('aria-selected'),'true');assert.equal(payment.tabIndex,-1);
  assert.equal(host.querySelector('#fin-preview-panel-invoice').hidden,false);
  assert.equal(host.querySelector('#fin-preview-panel-payment').hidden,true);
  assert.equal(host.querySelector('img').getAttribute('src'),'/preview?page=1');
  invoice.dispatchEvent(new w.KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true,cancelable:true}));
  assert.equal(w.document.activeElement,payment);assert.equal(payment.getAttribute('aria-selected'),'true');
  assert.equal(host.querySelector('#fin-preview-panel-invoice').hidden,true);
  assert.equal(host.querySelector('#fin-preview-panel-payment').hidden,false);
  payment.dispatchEvent(new w.KeyboardEvent('keydown',{key:'Home',bubbles:true,cancelable:true}));
  assert.equal(w.document.activeElement,invoice);assert.equal(calls.length,2);
  await w.FinancePreviews.render({...item,id:'app-2',files:[{kind:'payment'}]});
  assert.equal(host.querySelectorAll('[role="tab"]').length,1);
  assert.equal(host.querySelector('#fin-preview-tab-invoice'),null);
  assert.equal(host.querySelector('#fin-preview-panel-payment').hidden,false);
  assert.match(calls.at(-1)[0],/applications\/app-2\/attachment-preview\?kind=payment/);
});
test('late preview responses never populate a closed dialog and failures leave the original download available',async t=>{
  let resolve;const {w,dialog,host}=setup(t,()=>new Promise(done=>{resolve=done;}));
  const pending=w.FinancePreviews.render(item);await tick();dialog.close();
  resolve({ok:true,json:async()=>({pages:[{src:'/old',thumbnail:'/old-thumb',width:100,height:100}]})});await pending;
  assert.equal(host.querySelector('img'),null);
  dialog.open=true;const link=w.document.createElement('a');link.href='/download';dialog.append(link);
  w.fetch=async()=>({ok:false,json:async()=>({detail:'无法预览此发票，请下载原文件查看；PDF 预览最多支持 5 页'})});
  await w.FinancePreviews.render(item);assert.match(host.textContent,/下载原文件/);assert.equal(link.getAttribute('href'),'/download');
});

test('local PDF uses private rendered pages and image previews revoke temporary URLs on close',async t=>{
  const {w,calls,viewers}=setup(t),owner=w.document.getElementById('finance-dialog');owner.open=true;
  const revoked=[],blobs=[];w.URL.createObjectURL=blob=>{blobs.push(blob);return 'blob:local-'+blobs.length;};w.URL.revokeObjectURL=url=>revoked.push(url);
  await w.FinancePreviews.openFile({file:new w.File(['pdf'],'invoice.pdf',{type:''}),owner});
  assert.equal(calls[0][0],'/api/finance/invoices/preview');assert.equal(calls[0][1].method,'POST');
  assert.equal(calls[0][1].body.get('invoice').name,'invoice.pdf');assert.equal(viewers[0].options.dataSource.length,2);
  assert.equal(w.document.querySelector('iframe'),null);viewers[0].close();assert.equal(owner.open,true);
  w.Image=class{async decode(){}naturalWidth=1600;naturalHeight=900;};
  await w.FinancePreviews.openFile({file:new w.File(['image'],'invoice.png',{type:'image/png'}),owner});
  assert.equal(viewers[1].options.dataSource[0].width,1600);assert.equal(viewers[1].options.dataSource[0].src,'blob:local-1');
  assert.equal(calls.length,1);owner.close();assert.equal(viewers[1].open,false);assert.deepEqual(revoked,['blob:local-1']);
});

test('retained invoices preview through the scoped attachment endpoint and discard late responses',async t=>{
  const {w,calls,viewers}=setup(t),owner=w.document.getElementById('finance-dialog');owner.open=true;
  await w.FinancePreviews.openFile({appId:'app/1',fileId:'file+2',owner});
  assert.equal(calls[0][0],'/api/finance/applications/app%2F1/attachment-preview?kind=invoice&file_id=file%2B2');
  assert.equal(viewers[0].options.dataSource.length,2);w.FinancePreviews.reset();
  let done;w.fetch=()=>new Promise(resolve=>{done=resolve;});
  const pending=w.FinancePreviews.openFile({appId:'app-1',fileId:'old',owner});owner.close();
  done({ok:true,json:async()=>({pages:[{src:'/late',width:100,height:100}]})});await pending;
  assert.equal(viewers.length,1);assert.equal(w.document.getElementById('fin-invoice-viewer').open,false);
});
