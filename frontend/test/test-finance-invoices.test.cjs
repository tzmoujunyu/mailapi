const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {JSDOM}=require('jsdom');
const assets=path.resolve(__dirname,'../../mailapi_shared/static');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const fields={number:'20261122000000000001',code:'',date:'2026-11-22',total:'123.45',check_code:''};
const item={id:'app-1',username:'alice',project:'测试<发票>',version:2,status:'pending',invoice:{file_id:'file-1',fields,recognition:{fields},verification:{status:'unverified',revision:3}}};
function setup(t,handler){
  const dom=new JSDOM(fs.readFileSync(path.join(assets,'test-features.html'),'utf8'),{url:'http://localhost/test-features#view-finance',runScripts:'outside-only'});
  t.after(()=>dom.window.close());const w=dom.window,el=id=>w.document.getElementById(id),calls=[];
  w.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  w.HTMLDialogElement.prototype.close=function(){this.open=false;this.dispatchEvent(new w.Event('close'));};
  w.fetch=async(url,options={})=>{calls.push([url,options]);return {ok:true,json:async()=>handler?handler(url,options):{item,checks:[]}};};
  w.eval(fs.readFileSync(path.join(assets,'test-finance-invoices.js'),'utf8'));
  return {w,el,calls};
}

test('invoice details require confirmation and retain leading zeros for ordinary invoice codes',t=>{
  const {w,el}=setup(t);w.FinanceInvoices.fill({...item,invoice:{file_id:'file-1',fields:{...fields,number:'00001234',code:'012002600111'}}});
  assert.equal(el('fin-inv-number').value,'00001234');assert.equal(el('fin-inv-code').required,true);
  assert.throws(()=>w.FinanceInvoices.getFields(),/勾选确认/);
  el('fin-inv-confirm').checked=true;assert.equal(w.FinanceInvoices.getFields()[0].fields.code,'012002600111');
  el('fin-inv-number').value=fields.number;el('fin-inv-number').dispatchEvent(new w.Event('input'));
  assert.equal(el('fin-inv-code').disabled,true);assert.equal(el('fin-inv-code').value,'');assert.equal(el('fin-inv-confirm').checked,false);
});

test('late local recognition preserves manual edits and cannot populate a closed or replaced form',async t=>{
  let resolve;const {w,el}=setup(t,()=>new Promise(done=>{resolve=done;}));
  w.FinanceInvoices.fill(null);el('finance-dialog').showModal();
  Object.defineProperty(el('finance-invoice'),'files',{configurable:true,value:[new w.File(['image'],'invoice.png',{type:'image/png'})]});
  el('finance-invoice').dispatchEvent(new w.Event('change'));await tick();assert.equal(el('finance-submit').disabled,true);
  el('fin-inv-number').value='20261122000000000002';el('fin-inv-number').dispatchEvent(new w.Event('input'));
  resolve({recognition:{fields,method:'ocr',message:'请核对识别信息'}});await tick();await tick();
  assert.equal(el('fin-inv-number').value,'20261122000000000002');assert.equal(el('fin-inv-total').value,'123.45');assert.equal(el('finance-submit').disabled,false);
  el('fin-inv-recognize').click();await tick();el('finance-dialog').close();w.FinanceInvoices.fill(null);
  resolve({recognition:{fields,method:'ocr',message:'请核对识别信息'}});await tick();await tick();
  assert.equal(el('fin-inv-number').value,'');assert.equal(el('finance-submit').disabled,false);
});

test('clearing a file during recognition releases the submit control and discards the late result',async t=>{
  let resolve;const {w,el}=setup(t,()=>new Promise(done=>{resolve=done;}));w.FinanceInvoices.fill(null);el('finance-dialog').showModal();
  Object.defineProperty(el('finance-invoice'),'files',{configurable:true,value:[new w.File(['image'],'invoice.png')]});el('finance-invoice').dispatchEvent(new w.Event('change'));await tick();
  el('fin-invoice-cards').querySelector('[data-invoice-remove]').click();
  assert.equal(el('finance-submit').disabled,false);resolve({recognition:{fields,method:'ocr',message:'请核对识别信息'}});await tick();await tick();
  assert.equal(el('fin-inv-number').value,'');
});

test('recognize again refills cleared fields but preserves edits made during the new request',async t=>{
  let resolve;const {w,el,calls}=setup(t,()=>new Promise(done=>{resolve=done;}));
  w.FinanceInvoices.fill(null);el('finance-dialog').showModal();
  Object.defineProperty(el('finance-invoice'),'files',{configurable:true,value:[new w.File(['invoice'],'invoice.pdf')]});
  el('finance-invoice').dispatchEvent(new w.Event('change'));await tick();
  resolve({recognition:{fields,method:'pdf_text',message:'请核对识别信息'}});await tick();await tick();
  for(const key of ['number','date','total']){el('fin-inv-'+key).value='';el('fin-inv-'+key).dispatchEvent(new w.Event('input'));}
  el('fin-inv-confirm').checked=true;el('fin-inv-recognize').click();await tick();
  assert.equal(el('fin-inv-confirm').checked,false);
  el('fin-inv-check-code').value='123456';el('fin-inv-check-code').dispatchEvent(new w.Event('input'));
  resolve({recognition:{fields,method:'pdf_text',message:'请核对识别信息'}});await tick();await tick();
  assert.equal(el('fin-inv-number').value,fields.number);assert.equal(el('fin-inv-date').value,fields.date);
  assert.equal(el('fin-inv-total').value,fields.total);assert.equal(el('fin-inv-check-code').value,'123456');
  assert.equal(el('fin-inv-status').textContent,'');assert.equal(calls.length,2);
});

test('payment requirement follows the invoice total and retains an existing nonempty attachment',async t=>{
  const {w,el}=setup(t,()=>({recognition:{fields:{...fields,total:'1000.00'},method:'ocr',message:'请核对识别信息'}}));
  w.FinanceInvoices.fill(item);el('finance-dialog').showModal();
  for(const [total,required] of [['999.99',false],['1000.00',true],['1000.01',true]]){
    el('fin-inv-total').value=total;el('fin-inv-total').dispatchEvent(new w.Event('input'));
    assert.equal(el('finance-payment').required,required);el('fin-inv-confirm').checked=true;
    if(required)assert.throws(()=>w.FinanceInvoices.getFields(),/必须提交支付记录/);
    else assert.equal(w.FinanceInvoices.getFields()[0].fields.total,total);
  }
  Object.defineProperty(el('finance-payment'),'files',{configurable:true,value:[new w.File(['receipt'],'receipt.png')]});
  el('finance-payment').dispatchEvent(new w.Event('change'));
  assert.equal(w.FinanceInvoices.getFields()[0].fields.total,'1000.01');
  Object.defineProperty(el('finance-payment'),'files',{configurable:true,value:[]});
  w.FinanceInvoices.fill({...item,invoice:{file_id:'file-1',fields:{...fields,total:'1000.00'}},files:[{kind:'payment',id:'payment-1',size:7}]});
  assert.equal(el('finance-payment').required,false);el('fin-inv-confirm').checked=true;
  assert.equal(w.FinanceInvoices.getFields()[0].fields.total,'1000.00');
  w.FinanceInvoices.fill(item);el('fin-inv-recognize').click();await tick();await tick();
  assert.equal(el('finance-payment').required,true);
  assert.equal(el('finance-amount').disabled,true);assert.equal(el('fin-manual-expense').hidden,true);assert.equal(el('fin-project-hint'),null);
  assert.equal(el('fin-payment-hint').textContent,'若至少一张发票的金额≥1000元，必须提交支付记录');
});

test('ordinary users can inspect checks while only admins can record a separate tax result',async t=>{
  const {w,el,calls}=setup(t);w.FinanceInvoices.start(false);
  el('finance-rows').innerHTML=w.FinanceInvoices.summary(item);el('finance-rows').querySelector('button').click();await tick();
  assert.equal(el('fin-invoice-check-form').hidden,true);assert.match(el('fin-check-summary').textContent,/测试<发票>/);assert.equal(el('fin-check-summary').querySelector('img'),null);
  w.FinanceInvoices.start(true);el('fin-check-refresh').click();await tick();
  assert.equal(el('fin-invoice-check-form').hidden,false);assert.equal(el('fin-check-legacy').hidden,true);
  el('fin-check-result').value='verified';el('fin-check-note').value='人工查验结果';el('fin-invoice-check-form').dispatchEvent(new w.Event('submit',{cancelable:true}));await tick();await tick();
  const [,options]=calls.find(([url])=>url.endsWith('/invoice/verify'));assert.deepEqual(JSON.parse(options.body),{status:'verified',note:'人工查验结果',version:2,revision:3,file_id:'file-1'});
  assert.ok(!calls.some(([url])=>url.endsWith('/review')));assert.equal(el('fin-check-save').disabled,false);
});

test('multiple invoices keep separate fields, share one confirmation, and apply the per-invoice payment rule',async t=>{
  const {w,el}=setup(t,(url,options)=>{
    const name=options.body.get('invoice').name,index=name==='a.pdf'?1:name==='b.pdf'?2:3;
    return {recognition:{fields:{...fields,number:'2026121000000000000'+index,total:index===3?'1000.00':'600.00'},message:'请核对识别信息'}};
  });
  w.FinanceInvoices.fill(null);el('finance-dialog').showModal();
  const upload=(id,names)=>{Object.defineProperty(el(id),'files',{configurable:true,value:names.map(name=>new w.File(['fixture '+name],name,{type:'application/pdf'}))});el(id).dispatchEvent(new w.Event('change'));};
  upload('finance-invoice',['a.pdf']);await tick();await tick();
  el('fin-invoice-cards').querySelector('[data-invoice-add]').click();
  upload('finance-invoice',['b.pdf']);await tick();await tick();
  assert.equal(w.FinanceInvoices.files('invoice').length,2);
  assert.match(el('fin-invoices-total').textContent,/1,200\.00/);assert.equal(el('finance-payment').required,false);
  el('fin-inv-confirm').checked=true;assert.equal(w.FinanceInvoices.getFields().length,2);
  el('fin-invoice-cards').querySelector('[data-invoice-select]').click();
  assert.equal(el('fin-inv-number').value,'20261210000000000001');assert.equal(el('fin-inv-confirm').checked,true);
  el('fin-invoice-cards').querySelector('[data-invoice-add]').click();
  upload('finance-invoice',['large.pdf']);await tick();await tick();
  assert.equal(el('finance-payment').required,true);el('fin-inv-confirm').checked=true;
  assert.throws(()=>w.FinanceInvoices.getFields(),/必须提交支付记录/);
  upload('finance-payment',['receipt-a.pdf','receipt-b.pdf']);
  assert.equal(w.FinanceInvoices.files('payment').length,2);assert.equal(w.FinanceInvoices.getFields().length,3);
  while(el('fin-payment-cards').querySelector('[data-payment-remove]'))el('fin-payment-cards').querySelector('[data-payment-remove]').click();
  assert.equal(el('finance-payment').required,true);
  el('fin-invoice-cards').querySelectorAll('[data-invoice-remove]')[2].click();
  assert.equal(el('finance-payment').required,false);assert.match(el('fin-invoices-total').textContent,/1,200\.00/);
  el('fin-inv-confirm').checked=true;
  assert.equal(w.FinanceInvoices.getFields().length,2);
});

test('attachment limits leave selected files intact and invoice filenames are escaped',async t=>{
  const {w,el,calls}=setup(t,()=>({recognition:{fields,message:'请核对识别信息'}}));w.FinanceInvoices.fill(null);el('finance-dialog').showModal();
  Object.defineProperty(el('finance-invoice'),'files',{configurable:true,value:Array.from({length:6},(_,i)=>new w.File(['fixture'],i+'.pdf'))});
  el('finance-invoice').dispatchEvent(new w.Event('change'));assert.match(el('fin-form-status').textContent,/一个文件/);assert.equal(calls.length,0);
  Object.defineProperty(el('finance-invoice'),'files',{configurable:true,value:[new w.File(['fixture'],'<img src=x onerror=alert(1)>.pdf')]});
  el('finance-invoice').dispatchEvent(new w.Event('change'));await tick();await tick();
  assert.equal(el('fin-invoice-cards').querySelector('img'),null);assert.match(el('fin-invoice-cards').textContent,/<img src=x/);
  assert.equal(w.FinanceInvoices.files('invoice').length,1);
});

test('the verification picker binds the selected invoice id and its own revision',async t=>{
  const multi={...item,invoices:[item.invoice,{...item.invoice,file_id:'file-2',fields:{...fields,number:'20261210000000000002'},verification:{status:'unverified',revision:8}}]};
  const {w,el,calls}=setup(t,()=>({item:multi,checks:[]}));w.FinanceInvoices.start(true);
  el('finance-rows').innerHTML=w.FinanceInvoices.summary(multi);el('finance-rows').querySelector('button').click();await tick();
  assert.equal(el('fin-check-picker-label').hidden,false);el('fin-check-picker').value='file-2';el('fin-check-picker').dispatchEvent(new w.Event('change'));
  assert.match(el('fin-check-summary').textContent,/20261210000000000002/);
  el('fin-check-result').value='verified';el('fin-check-note').value='第二张票查验';el('fin-invoice-check-form').dispatchEvent(new w.Event('submit',{cancelable:true}));await tick();await tick();
  const payload=JSON.parse(calls.find(([url])=>url.endsWith('/invoice/verify'))[1].body);
  assert.equal(payload.file_id,'file-2');assert.equal(payload.revision,8);
});

test('adding an empty invoice slot never opens the picker; clicking that slot attaches exactly there',async t=>{
  const {w,el}=setup(t,()=>({recognition:{fields,message:'请核对识别信息'}}));
  w.FinanceInvoices.fill(item);el('finance-dialog').showModal();let picks=0,preview;
  el('finance-invoice').click=()=>{picks++;};
  w.FinancePreviews={openFile:async value=>{preview=value;}};
  el('fin-invoice-cards').querySelector('[data-invoice-add]').click();
  assert.equal(picks,0);assert.equal(el('fin-inv-editor').disabled,true);
  assert.equal(el('fin-invoices-count').textContent,'1 张发票');
  el('fin-inv-confirm').checked=true;
  assert.equal(w.FinanceInvoices.getFields().length,1);
  assert.equal(el('fin-inv-editor').contains(el('fin-inv-confirm')),false);
  assert.ok(el('fin-inv-confirm').compareDocumentPosition(el('finance-submit'))&w.Node.DOCUMENT_POSITION_FOLLOWING);
  el('finance-project').value='空白窗口不阻止提交';assert.equal(el('finance-form').checkValidity(),true);
  const key=w.FinanceInvoices.draft().invoices[1].key;
  el('fin-invoice-cards').querySelectorAll('[data-invoice-select]')[1].click();assert.equal(picks,1);
  Object.defineProperty(el('finance-invoice'),'files',{configurable:true,value:[new w.File(['file'],'second.pdf',{type:'application/pdf'})]});
  el('finance-invoice').dispatchEvent(new w.Event('change'));await tick();await tick();
  assert.equal(w.FinanceInvoices.files('invoice')[0].key,key);assert.equal(w.FinanceInvoices.draft().invoices[0].file_id,'file-1');
  assert.equal(el('fin-inv-confirm').checked,false);
  el('fin-invoice-cards').querySelectorAll('[data-invoice-select]')[1].click();await tick();
  assert.equal(preview.file.name,'second.pdf');assert.equal(preview.owner,el('finance-dialog'));assert.equal(picks,1);
  el('fin-invoice-cards').querySelector('[data-invoice-select]').click();await tick();
  assert.equal(preview.appId,'app-1');assert.equal(preview.fileId,'file-1');assert.equal(picks,1);
});

function dragFixture(t){
  const fixture=setup(t,()=>({recognition:{fields,message:'请核对识别信息'}}));
  const {w,el}=fixture;
  w.URL.createObjectURL=file=>'blob:'+file.name;w.URL.revokeObjectURL=()=>{};
  w.FinanceInvoices.fill(null);el('finance-dialog').showModal();
  const file=(name,type='')=>new w.File(['fixture'],name,{type});
  function drag(type,target,files,types=['Files']){
    const event=new w.Event(type,{bubbles:true,cancelable:true});
    const items=files.map(file=>({kind:'file',type:file.type}));
    Object.defineProperty(event,'dataTransfer',{value:{types,items,files:type==='drop'?files:[],dropEffect:''}});
    el(target).dispatchEvent(event);return event;
  }
  return {...fixture,file,drag};
}

test('PDFs dropped anywhere in the form fill gaps in order, append and never replace an invoice',async t=>{
  const {w,el,calls,file,drag}=dragFixture(t),invoices=w.FinanceInvoices;
  invoices.fill({...item,invoices:[item.invoice,{fields:{}},{...item.invoice,file_id:'file-3'}]});
  const firstEmpty=invoices.draft().invoices[1].key;
  const files=[file('one.pdf','application/pdf'),file('two.PDF','application/pdf')];
  assert.equal(drag('dragenter','finance-project',files).dataTransfer.dropEffect,'copy');
  assert.equal(el('fin-drop-invoice').hidden,false);
  assert.ok(el('fin-drop-payment').hidden&&el('fin-drop-note').hidden);
  drag('drop','finance-payment',files);await tick();await tick();
  assert.equal(invoices.files('invoice')[0].key,firstEmpty);
  assert.equal(invoices.draft().invoices.map(e=>e.file_id).join(','),'file-1,,file-3,');
  assert.equal(invoices.files('invoice').map(e=>e.file.name).join(','),'one.pdf,two.PDF');
  assert.equal(invoices.files('payment').length,0);
  assert.equal(calls.length,2);assert.equal(invoices.draft().invoices[3].fields.total,fields.total);
  assert.equal(el('fin-inv-confirm').checked,false);
  drag('drop','finance-project',Array(17).fill(file('extra.pdf')));
  assert.match(el('fin-form-status').textContent,/20/);
  assert.equal(calls.length,2);assert.equal(invoices.draft().invoices.length,4);
  drag('drop','finance-dialog',Array.from({length:16},(_,i)=>file(i+'.pdf')));
  assert.equal(invoices.draft().invoices.length,20);
  await tick();await tick();assert.equal(calls.length,18);
});

test('image drags show only receipt and note targets, and do not fall through to invoices',t=>{
  const {w,el,calls,file,drag}=dragFixture(t);
  const images=[file('a.jpg','image/jpeg'),file('b.png','image/png'),file('c.webp','image/webp')];
  drag('dragenter','finance-project',images);
  assert.equal(el('fin-drop-invoice').hidden,true);
  assert.ok(!el('fin-drop-payment').hidden&&!el('fin-drop-note').hidden);
  assert.equal(drag('dragover','fin-drop-payment',images).dataTransfer.dropEffect,'copy');
  assert.ok(el('fin-drop-payment').classList.contains('is-drop-target'));
  drag('drop','fin-drop-payment',images);
  assert.equal(w.FinanceInvoices.files('payment').length,3);
  assert.equal(w.FinanceInvoices.files('note').length,0);
  drag('dragenter','finance-invoice',images);drag('drop','finance-invoice',images);
  assert.equal(w.FinanceInvoices.files('invoice').length,0);
  drag('dragenter','finance-invoice',images);drag('drop','fin-drop-note',images);
  assert.equal(w.FinanceInvoices.draft().notes.length,3);
  assert.equal(el('fin-note-images').querySelectorAll('img').length,3);
  assert.equal(calls.length,0);
  assert.equal(el('fin-file-drop').hidden,true);
});

test('no-invoice drag accepts only note images, even if the browser hides MIME before drop',t=>{
  const {w,el,file,drag}=dragFixture(t);
  el('fin-manual-expense').hidden=false;el('fin-invoiced-expense').hidden=true;
  const images=[file('screenshot.PNG')];
  drag('dragenter','finance-project',images);
  assert.ok(el('fin-drop-payment').hidden&&el('fin-drop-invoice').hidden);
  assert.equal(el('fin-drop-note').hidden,false);
  drag('drop','fin-drop-payment',images);
  drag('drop','fin-drop-note',[file('ticket.pdf','application/pdf')]);
  assert.equal(w.FinanceInvoices.files('payment').length,0);
  assert.equal(w.FinanceInvoices.files('invoice').length,0);
  assert.equal(w.FinanceInvoices.files('note').length,0);
  drag('drop','fin-drop-note',images);
  assert.equal(w.FinanceInvoices.files('note').length,1);
});

test('an external drag cancelled without dragleave releases the overlay',t=>{
  const {w,el,drag,file}=dragFixture(t);
  let expire;
  const timer=w.setTimeout.bind(w);
  w.setTimeout=(fn,ms)=>ms===2000?(expire=fn,1):timer(fn,ms);
  drag('dragenter','finance-dialog',[file('ticket.pdf','application/pdf')]);
  assert.equal(el('fin-file-drop').hidden,false);
  expire();
  assert.equal(el('fin-file-drop').hidden,true);
  drag('dragenter','finance-dialog',[file('note.jpg','image/jpeg')]);
  el('finance-dialog').dispatchEvent(new w.Event('pointermove',{bubbles:true}));
  assert.equal(el('fin-file-drop').hidden,true);
});

test('invalid batches, nested dialogs, read-only preview and text drags never add attachments',t=>{
  const {w,el,file,drag,calls}=dragFixture(t);
  const pdf=[file('a.pdf','application/pdf')],images=[file('a.png','image/png')];
  assert.equal(drag('dragenter','finance-project',[],['text/plain']).defaultPrevented,false);
  for(const files of [[...pdf,...images],[file('file.exe','application/octet-stream')],[...images,file('test.gif','image/gif')],Array(21).fill(images[0])]){
    drag('dragenter','finance-project',files);drag('drop','fin-drop-note',files);
    assert.equal(el('fin-file-drop').hidden,true);
  }
  drag('dragenter','finance-project',pdf);drag('dragleave','finance-project',pdf);
  assert.equal(el('fin-file-drop').hidden,true);
  drag('dragenter','finance-project',images);el('finance-dialog').close();
  assert.equal(el('fin-file-drop').hidden,true);
  el('finance-dialog').showModal();el('fin-no-invoice-confirm').showModal();
  drag('drop','finance-project',pdf);el('fin-no-invoice-confirm').close();
  el('finance-form').inert=true;drag('drop','finance-project',pdf);el('finance-form').inert=false;
  w.SitePreview={readOnly:true};drag('drop','finance-project',pdf);
  assert.equal(calls.length,0);
  for(const kind of ['invoice','payment','note'])assert.equal(w.FinanceInvoices.files(kind).length,0);
});

test('empty-only forms cannot submit, slots stop at twenty and total limit uses only uploaded invoices',t=>{
  const {w,el}=setup(t);w.FinanceInvoices.fill(null);el('finance-dialog').showModal();
  el('fin-inv-confirm').checked=true;assert.throws(()=>w.FinanceInvoices.getFields(),/至少上传一张/);
  for(let i=0;i<22;i++)el('fin-invoice-cards').querySelector('[data-invoice-add]').click();
  assert.equal(el('fin-invoice-cards').querySelectorAll('[data-invoice-slot]').length,20);
  assert.equal(el('fin-invoice-cards').querySelector('[data-invoice-add]').disabled,true);
  const multi={...item,invoices:[{file_id:'a',fields:{...fields,total:'6000.00'}},{file_id:'b',fields:{...fields,number:'20261122000000000002',total:'4000.00'}}],files:[{kind:'payment',id:'receipt',size:8}]};
  w.FinanceInvoices.fill(multi);el('fin-inv-confirm').checked=true;
  assert.equal(w.FinanceInvoices.getFields().length,2);
  el('fin-invoice-cards').querySelectorAll('[data-invoice-select]')[1].click();
  el('fin-inv-total').value='4000.01';el('fin-inv-total').dispatchEvent(new w.Event('input'));el('fin-inv-confirm').checked=true;
  assert.throws(()=>w.FinanceInvoices.getFields(),/不能超过 10000/);
});

test('note thumbnails support preview, removal and twenty images independent of other files',t=>{
  const {w,el}=setup(t);w.FinanceInvoices.fill(item);el('finance-dialog').showModal();
  const released=[];w.URL.createObjectURL=file=>'blob:'+file.name;w.URL.revokeObjectURL=url=>released.push(url);
  let preview;w.FinancePreviews={openFile:async value=>{preview=value;}};
  const select=(count,type)=>{
    const files=Array.from({length:count},(_,i)=>new w.File(['image'],i+'.png',{type}));
    Object.defineProperty(el('finance-note-files'),'files',{configurable:true,value:files});
    el('finance-note-files').dispatchEvent(new w.Event('change'));
  };
  select(1,'application/pdf');assert.match(el('fin-form-status').textContent,/仅支持/);
  select(21,'image/png');assert.match(el('fin-form-status').textContent,/20/);
  select(20,'image/png');
  assert.equal(el('fin-note-images').querySelectorAll('img').length,20);
  assert.equal(el('finance-note-files').disabled,true);
  el('fin-note-images').querySelector('img').click();
  assert.equal(preview.kind,'note');assert.equal(preview.file.name,'0.png');
  el('fin-note-images').querySelector('[data-note-remove]').click();
  assert.equal(el('finance-note-files').disabled,false);
  assert.equal(w.FinanceInvoices.files('note').length,19);
  assert.equal(w.FinanceInvoices.draft().notes.length,19);
  el('finance-dialog').close();
  assert.equal(new Set(released).size,20);
});
