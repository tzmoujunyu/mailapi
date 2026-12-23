const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {JSDOM}=require('jsdom');
const assets=path.resolve(__dirname,'../../mailapi_shared/static');
const read=name=>fs.readFileSync(path.join(assets,name),'utf8');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
async function setup(t,{drafts=new Map(),active='',admin=false,preview=false}={}){
  const dom=new JSDOM(read('test-features.html'),{url:'http://localhost/test-features#view-finance',runScripts:'outside-only'}),w=dom.window;
  t.after(()=>w.close());
  w.URL.createObjectURL=()=> 'blob:test';w.URL.revokeObjectURL=()=>{};
  const el=id=>w.document.getElementById(id),requests=[];
  if(preview)w.SitePreview={readOnly:true};
  w.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  w.HTMLDialogElement.prototype.close=function(value){if(this.open){if(value!==undefined)this.returnValue=value;this.open=false;this.dispatchEvent(new w.Event('close'));}};
  if(active)w.sessionStorage.setItem('finance.active-draft',active);
  const originalTimeout=w.setTimeout.bind(w);w.setTimeout=(fn,ms)=>originalTimeout(fn,ms===700?15:ms);
  const publicItem=item=>({...item,files:Object.entries(item.blobs).map(([key,file])=>{const [kind,slot]=key.split(':');return {id:kind+'-'+slot,kind,slot,original_name:file.name,content_type:file.type,size:file.size};})});
  let fail=false,hold=null;
  w.fetch=async(url,options={})=>{
    requests.push([url,options]);const method=options.method||'GET';
    if(url==='/api/finance/drafts')return {ok:true,json:async()=>({items:[...drafts.values()].map(publicItem)})};
    if(url.startsWith('/api/finance/drafts/')){
      const id=url.split('/')[4].split('?')[0];
      if(method==='PUT'){
        if(hold)await hold;
        if(fail)return {ok:false,status:503,json:async()=>({detail:'保存失败'})};
        const before=drafts.get(id),revision=Number(options.body.get('revision'));
        if(revision!==(before?.revision||0))return {ok:false,status:409,json:async()=>({detail:'草稿已在其他页面更新，请关闭后重新打开草稿'})};
        const fields=JSON.parse(options.body.get('fields')),blobs={...before?.blobs};
        for(const [kind,part,collection] of [['invoice','invoice','invoices'],['payment','payment_record','payments'],['note','note_images','notes']]){
          if(fields[collection])for(const key of Object.keys(blobs))if(key.startsWith(kind+':')&&!fields[collection].some(entry=>key===kind+':'+entry.key))delete blobs[key];
          const slots=JSON.parse(options.body.get(kind+'_keys')||'[]');
          options.body.getAll(part).forEach((file,index)=>{blobs[kind+':'+slots[index]]=file;});
        }
        const item={id,revision:revision+1,fields,blobs,updated_at:new Date().toISOString()};drafts.set(id,item);
        return {ok:true,json:async()=>({item:publicItem(item)})};
      }
      if(url.includes('/files/'))return {ok:true,blob:async()=>new w.Blob(['restored attachment'],{type:'application/pdf'})};
      if(method==='DELETE'){drafts.delete(id);return {ok:true,json:async()=>({ok:true})};}
      return {ok:true,json:async()=>({item:publicItem(drafts.get(id))})};
    }
    if(url==='/api/finance/invoices/analyze')return {ok:true,json:async()=>({recognition:{fields:{},method:'manual',message:'请手动填写'}})};
    if(url==='/api/finance/groups')return {ok:true,json:async()=>({items:[{id:'g1',name:'组一'},{id:'g2',name:'组二'}]})};
    if(url==='/api/admin/finance/payers')return {ok:true,json:async()=>({items:[{id:'alice',username:'alice',groups:[{id:'g1',name:'组一'}]}]})};
    if(method==='POST'&&url.endsWith('/finance/applications')){
      if(fail)return {ok:false,status:409,json:async()=>({detail:'发票已占用'})};
      drafts.delete(options.body.get('draft_id'));return {ok:true,json:async()=>({item:{id:'submitted'}})};
    }
    return {ok:true,json:async()=>({items:[]})};
  };
  w.eval(read('test-finance-invoices.js'));w.eval(read('test-finance-drafts.js'));
  w.eval(read('test-finance.js')+'\nwindow.fc=financeController;');
  w.fc.start(admin,'admin');await w.fc.load();await tick();await tick();
  const input=(id,value)=>{el(id).value=value;el(id).dispatchEvent(new w.Event('input',{bubbles:true}));};
  const open=()=>{el('finance-open-form').click();if(admin)el('fin-apply-self').click();el('fin-apply-invoice').click();};
  const upload=(id,name)=>{if(id==='finance-invoice'&&w.FinanceInvoices.draft().invoices.every(entry=>entry.file_id||w.FinanceInvoices.files('invoice').some(file=>file.key===entry.key)))el('fin-invoice-cards').querySelector('[data-invoice-add]').click();const value=new w.File(['attachment'],name,{type:'application/pdf'});Object.defineProperty(el(id),'files',{configurable:true,value:[value]});el(id).dispatchEvent(new w.Event('change',{bubbles:true}));return value;};
  return {w,el,requests,drafts,input,open,upload,fail:value=>fail=value,hold:value=>hold=value};
}
const autosave=()=>new Promise(resolve=>setTimeout(resolve,50));
test('autosaves partial text and both files, subsequent typing does not reupload attachments',async t=>{
  const f=await setup(t);f.open();f.input('finance-project','未填完的项目');f.input('finance-note','私密备注');
  f.upload('finance-payment','支付记录.pdf');await autosave();
  assert.equal(f.drafts.size,1);const draft=[...f.drafts.values()][0];assert.equal(draft.fields.application_note,'私密备注');assert.ok(Object.keys(draft.blobs).some(key=>key.startsWith('payment:')));
  f.input('finance-note','第二次修改');await autosave();
  const puts=f.requests.filter(([,o])=>o.method==='PUT');assert.equal(puts.length,2);assert.equal(puts[1][1].body.has('payment_record'),false);
  assert.equal(f.el('fin-draft-status').textContent,'草稿已保存');
  assert.equal(f.el('finance-pending').textContent,'0');
});
test('refresh restores server text and attachments, requires invoice confirmation and submits the saved revision',async t=>{
  const f=await setup(t);f.open();f.input('finance-project','恢复演示');f.input('finance-note','恢复备注');f.input('fin-expense-group','g2');
  f.upload('finance-payment','支付凭据.pdf');
  f.upload('finance-invoice','发票.pdf');
  f.input('fin-inv-number','20261124000000000001');f.input('fin-inv-date','2026-11-24');f.input('fin-inv-total','1000.00');await autosave();
  const id=[...f.drafts.keys()][0];const restored=await setup(t,{drafts:f.drafts,active:id});
  assert.equal(restored.el('finance-dialog').open,true);assert.equal(restored.el('finance-note').value,'恢复备注');
  assert.equal(restored.el('fin-expense-group').value,'g2');assert.equal(restored.el('fin-payment-name').textContent,'支付凭据.pdf');
  assert.equal(restored.el('fin-invoice-name').textContent,'发票.pdf');assert.equal(restored.el('finance-invoice').required,false);
  assert.equal(restored.el('fin-inv-confirm').checked,false);restored.el('fin-inv-confirm').checked=true;
  restored.el('finance-form').dispatchEvent(new restored.w.Event('submit',{cancelable:true}));await tick();await tick();
  const submission=restored.requests.find(([url,o])=>url==='/api/finance/applications'&&o.method==='POST')[1].body;
  assert.equal(submission.get('draft_id'),id);assert.equal(submission.get('draft_revision'),'1');
  assert.equal(submission.get('invoice').name,'发票.pdf');assert.equal(submission.get('payment_record').name,'支付凭据.pdf');
  assert.equal(restored.drafts.size,0);assert.equal(restored.el('finance-dialog').open,false);assert.equal(restored.w.sessionStorage.getItem('finance.active-draft'),null);
});
test('unsaved cancel and Escape offer stay, save-and-close, and discard; saved drafts close without interruption',async t=>{
  const f=await setup(t);f.open();f.input('finance-project','尚未保存');
  f.el('finance-dialog').dispatchEvent(new f.w.Event('cancel',{cancelable:true}));await tick();
  assert.equal(f.el('fin-draft-leave-dialog').open,true);f.el('fin-draft-stay').click();await tick();assert.equal(f.el('finance-dialog').open,true);
  const close=f.w.FinanceDrafts.close();await tick();f.el('fin-draft-discard-changes').click();await close;assert.equal(f.el('finance-dialog').open,false);
  f.open();f.input('finance-project','保存后关闭');await autosave();await f.w.FinanceDrafts.close();assert.equal(f.el('fin-draft-leave-dialog').open,false);
});
test('cancelling either file picker never closes the reimbursement dialog or opens a leave prompt',async t=>{
  const f=await setup(t);f.open();
  f.el('finance-invoice').click=()=>{};f.el('fin-invoice-cards').querySelector('[data-invoice-select]').click();
  for(const id of ['finance-invoice','finance-payment']){
    f.el(id).dispatchEvent(new f.w.Event('cancel',{bubbles:true}));await tick();
    assert.equal(f.el('finance-dialog').open,true);assert.equal(f.el('fin-draft-leave-dialog').open,false);
  }
  f.input('finance-project','取消选择后保留');
  f.el('finance-invoice').dispatchEvent(new f.w.Event('cancel',{bubbles:true}));await tick();
  assert.equal(f.el('finance-dialog').open,true);assert.equal(f.el('fin-draft-leave-dialog').open,false);
  assert.equal(f.el('finance-project').value,'取消选择后保留');assert.equal(f.w.FinanceInvoices.draft().invoices.length,1);
});
test('failed autosave guards refresh and closing; retry saves before closing without losing fields',async t=>{
  const f=await setup(t);f.open();f.fail(true);f.input('finance-note','断网时保留');await autosave();
  assert.match(f.el('fin-draft-status').textContent,/保存失败/);
  const leaving=new f.w.Event('beforeunload',{cancelable:true});f.w.dispatchEvent(leaving);assert.equal(leaving.defaultPrevented,true);
  const close=f.w.FinanceDrafts.close();await tick();f.el('fin-draft-save-close').click();await tick();assert.equal(f.el('finance-dialog').open,true);
  assert.match(f.el('fin-draft-leave-status').textContent,/保存未完成/);
  f.fail(false);f.el('fin-draft-save-close').click();await close;
  assert.equal(f.el('finance-dialog').open,false);assert.equal([...f.drafts.values()][0].fields.application_note,'断网时保留');
});
test('typing during an in-flight save is not falsely marked saved and save-and-close flushes the latest text',async t=>{
  const f=await setup(t);let release;f.hold(new Promise(resolve=>release=resolve));f.open();f.input('finance-project','第一版');await autosave();
  f.input('finance-project','第二版');const close=f.w.FinanceDrafts.close();await tick();f.el('fin-draft-save-close').click();release();f.hold(null);await close;
  assert.equal([...f.drafts.values()][0].fields.project,'第二版');assert.equal(f.el('finance-dialog').open,false);
});
test('stale tab conflicts cannot overwrite the server draft and a different account never restores a leftover id',async t=>{
  const f=await setup(t);f.open();f.input('finance-project','初稿');await autosave();const id=[...f.drafts.keys()][0];
  f.drafts.get(id).revision++;f.drafts.get(id).fields.project='其他设备更新';f.input('finance-project','过期页面的编辑');await autosave();
  assert.equal(f.drafts.get(id).fields.project,'其他设备更新');assert.match(f.el('fin-draft-status').textContent,/其他页面/);
  const other=await setup(t,{active:id});assert.equal(other.el('finance-dialog').open,false);assert.equal(other.drafts.size,0);
});

test('preview reads a saved draft and both attachments without autosaving or changing the administrator draft session',async t=>{
  const original=await setup(t);original.open();original.input('finance-project','用户草稿');original.input('finance-note','草稿备注');
  original.upload('finance-payment','payment.pdf');
  original.upload('finance-invoice','invoice.pdf');
  await autosave();const id=[...original.drafts.keys()][0];
  const f=await setup(t,{drafts:original.drafts,active:'administrator-draft',preview:true});
  assert.equal(f.el('finance-dialog').open,false);
  f.el('fin-draft-list').querySelector('button').click();await tick();await tick();
  assert.equal(f.el('finance-project').value,'用户草稿');assert.equal(f.el('finance-note').value,'草稿备注');
  assert.equal(f.el('fin-invoice-name').textContent,'invoice.pdf');assert.equal(f.el('fin-payment-name').textContent,'payment.pdf');
  f.input('finance-note','不会保存的预览修改');await autosave();
  assert.equal([...f.drafts.values()][0].fields.application_note,'草稿备注');
  assert.ok(f.requests.every(([,options])=>!options.method||options.method==='GET'));
  const leaving=new f.w.Event('beforeunload',{cancelable:true});f.w.dispatchEvent(leaving);assert.equal(leaving.defaultPrevented,false);
  await f.w.FinanceDrafts.close();assert.equal(f.el('finance-dialog').open,false);
  assert.equal(f.w.sessionStorage.getItem('finance.active-draft'),'administrator-draft');
});
test('administrator delegated draft restores payer and group rather than falling back to self',async t=>{
  const f=await setup(t,{admin:true});f.el('finance-open-form').click();f.el('fin-apply-other').click();f.el('fin-apply-invoice').click();await tick();
  f.el('fin-payer-user').value='alice';f.el('fin-payer-user').dispatchEvent(new f.w.Event('change',{bubbles:true}));f.input('finance-project','代提交草稿');await autosave();
  const id=[...f.drafts.keys()][0],again=await setup(t,{admin:true,drafts:f.drafts,active:id});
  assert.equal(again.el('fin-payer-user').value,'alice');assert.equal(again.el('fin-expense-group').value,'g1');assert.equal(again.el('finance-dialog-title').textContent,'替用户提交申请');
});

test('all invoice and payment files survive refresh and text edits do not reupload them',async t=>{
  const f=await setup(t);f.open();f.input('finance-project','多附件草稿');
  f.upload('finance-invoice','invoice-a.pdf');f.input('fin-inv-total','600.00');
  f.upload('finance-invoice','invoice-b.pdf');f.input('fin-inv-total','600.00');
  f.upload('finance-payment','payment-a.pdf');f.upload('finance-payment','payment-b.pdf');await autosave();
  const id=[...f.drafts.keys()][0],draft=f.drafts.get(id);
  assert.equal(Object.keys(draft.blobs).length,4);assert.equal(draft.fields.invoices.length,2);assert.equal(draft.fields.payments.length,2);
  const restored=await setup(t,{drafts:f.drafts,active:id});
  assert.equal(restored.w.FinanceInvoices.files('invoice').length,2);assert.equal(restored.w.FinanceInvoices.files('payment').length,2);
  assert.match(restored.el('fin-invoices-total').textContent,/1,200\.00/);assert.equal(restored.el('finance-payment').required,false);
  assert.equal(restored.el('fin-inv-confirm').checked,false);restored.input('finance-note','只改文字');await autosave();
  const last=restored.requests.filter(([,options])=>options.method==='PUT').at(-1)[1].body;
  assert.equal(last.getAll('invoice').length,0);assert.equal(last.getAll('payment_record').length,0);
  restored.el('fin-payment-cards').querySelector('[data-payment-remove]').click();await autosave();
  assert.equal(Object.keys(f.drafts.get(id).blobs).filter(key=>key.startsWith('payment:')).length,1);
});

test('blank invoice windows survive draft restore but are excluded from submission',async t=>{
  const f=await setup(t);f.open();f.input('finance-project','保留空白窗口');f.input('fin-expense-group','g1');f.upload('finance-invoice','invoice.pdf');await tick();await tick();
  f.input('fin-inv-number','20261124000000000001');f.input('fin-inv-date','2026-11-24');f.input('fin-inv-total','600.00');
  f.el('fin-invoice-cards').querySelector('[data-invoice-add]').click();await autosave();
  const id=[...f.drafts.keys()][0],restored=await setup(t,{drafts:f.drafts,active:id});
  assert.equal(restored.w.FinanceInvoices.draft().invoices.length,2);assert.equal(restored.w.FinanceInvoices.files('invoice').length,1);
  assert.equal(restored.el('fin-inv-confirm').checked,false);restored.el('fin-inv-confirm').checked=true;
  restored.el('fin-invoice-cards').querySelectorAll('[data-invoice-select]')[1].click();
  assert.equal(restored.el('finance-form').checkValidity(),true);
  restored.el('finance-form').dispatchEvent(new restored.w.Event('submit',{cancelable:true}));await tick();await tick();
  const form=restored.requests.find(([url,o])=>url==='/api/finance/applications'&&o.method==='POST')[1].body;
  assert.equal(form.getAll('invoice').length,1);assert.equal(JSON.parse(form.get('invoice_fields')).length,1);
});

test('no-invoice expense restores a private screenshot and only submits after confirmation',async t=>{
  const f=await setup(t);f.el('finance-open-form').click();f.el('fin-apply-no-invoice').click();
  assert.equal(f.el('fin-invoiced-expense').hidden,true);
  assert.equal(f.el('finance-note').required,true);
  assert.equal(f.el('finance-amount').max,'5000');
  assert.equal(f.el('fin-inv-confirm').disabled,true);
  assert.match(f.el('fin-manual-expense').textContent,/余老师或李老师/);
  f.input('finance-project','交通');f.input('finance-note','出差申请');f.input('finance-amount','5000');
  f.el('finance-form').dispatchEvent(new f.w.Event('submit',{cancelable:true}));await tick();
  assert.match(f.el('fin-form-status').textContent,/聊天截图/);
  const shot=new f.w.File(['shot'],'聊天.png',{type:'image/png'});
  Object.defineProperty(f.el('finance-note-files'),'files',{configurable:true,value:[shot]});
  f.el('finance-note-files').dispatchEvent(new f.w.Event('change',{bubbles:true}));
  await autosave();
  const restored=await setup(t,{drafts:f.drafts,active:[...f.drafts.keys()][0]});
  const {el,w,requests}=restored;
  assert.equal(el('finance-amount').value,'5000');assert.equal(el('finance-note').value,'出差申请');
  assert.equal(el('fin-note-images').querySelectorAll('img').length,1);
  const post=()=>requests.find(([url,o])=>url==='/api/finance/applications'&&o.method==='POST');
  const send=()=>el('finance-form').dispatchEvent(new w.Event('submit',{cancelable:true}));
  send();assert.ok(el('fin-no-invoice-confirm').open);el('fin-no-invoice-confirm').close();await tick();
  assert.ok(!post());assert.ok(el('finance-dialog').open);
  send();el('fin-no-invoice-ok').click();await tick();await tick();
  const body=post()[1].body;
  assert.equal(body.get('application_type'),'no_invoice');assert.equal(body.get('amount'),'5000');
  assert.equal(body.get('note_images').name,'聊天.png');
  for(const key of ['invoice','invoice_fields','payment_record'])assert.equal(body.has(key),false);
});
