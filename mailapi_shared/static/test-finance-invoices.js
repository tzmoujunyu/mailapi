/* Local invoice assistance and separately audited, manual tax verification. */
window.FinanceInvoices = (() => {
  const $=id=>document.getElementById(id),t=text=>window.SiteLanguage?.t(text)||text;
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const names={number:'发票号码',code:'发票代码',date:'开票日期',total:'价税合计（元）',check_code:'校验码（可选）'};
  const results={unverified:'待税务查验',verified:'查验通过',inconsistent:'票面信息不一致',not_found:'查无此票',voided:'发票已作废',unavailable:'暂无法查验'};
  let admin=false,editingId='',detailSeq=0,current=null,detailAbort=null,checkFile='',checks=[];
  const limit=20;
  let rows=[],payments=[],notes=[],active=0,editorSeq=0,pickerKey='',dragDepth=0;
  const hasFile=entry=>!!(entry.file||entry.file_id);
  const input=(prefix,key)=>$(prefix+'-'+key.replace('_','-'));
  const values=prefix=>Object.fromEntries(Object.keys(names).map(key=>[key,input(prefix,key).value.trim()]));
  const invoiceItems=item=>item?.invoices || (item?.invoice?[item.invoice]:[]);
  const amount=value=>/^\d+(?:\.\d{0,2})?$/.test(value||'')?Number(value.split('.')[0])*100+Number((value.split('.')[1]||'').padEnd(2,'0')):0;
  const money=cents=>'¥'+(cents/100).toLocaleString(document.documentElement.lang||'zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
  const changed=()=>document.dispatchEvent(new CustomEvent('finance:invoice-filled'));
  function message(id,text=''){ $(id).textContent=t(text); }
  async function api(url,options={}){
    const response=await fetch(url,{cache:'no-store',...options});const data=await response.json();
    if(!response.ok)throw new Error(t(typeof data.detail==='string'?data.detail:'请求失败'));return data;
  }
  function format(prefix){
    const digital=input(prefix,'number').value.replace(/\s/g,'').length===20;
    input(prefix,'code').required=!digital;input(prefix,'code').disabled=digital;
    if(digital)input(prefix,'code').value='';
  }
  function fillValues(prefix,fields){
    for(const key of Object.keys(names))input(prefix,key).value=fields?.[key]||'';
    format(prefix);
  }
  function row(fields={},file=null,file_id='',info=null,key=''){
    return {key:key||file_id||crypto.randomUUID(),fields:{...fields},file,file_id,info:info||file,touched:new Set(),busy:false,status:'',abort:null};
  }
  function sync(){if(rows[active])rows[active].fields=values('fin-inv');}
  function stop(){editorSeq++;for(const entry of rows){entry.abort?.abort();entry.busy=false;}}
  function controls(){
    const uploaded=rows.filter(hasFile);
    $('fin-inv-editor').disabled=!rows[active]||!hasFile(rows[active]);
    $('fin-inv-recognize').disabled=!!rows[active]?.busy;
    $('finance-submit').disabled=rows.some(entry=>entry.busy);
    $('finance-invoice').required=false;
    $('finance-payment').required=uploaded.some(entry=>amount(entry.fields.total)>=100000)&&!payments.some(entry=>entry.file?.size>0||entry.info?.size>0);
    invoiceCount(uploaded.length);
    $('fin-invoices-total').textContent=money(uploaded.reduce((sum,entry)=>sum+amount(entry.fields.total),0));
    message('fin-inv-status',rows[active]?.status||'');
  }
  function invoiceCount(count){
    $('fin-invoices-count').textContent=t(`${count} 张发票`);
  }
  function renderCards(labelsOnly=false){
    $('fin-invoice-cards').innerHTML=rows.map((entry,index)=>`<div data-invoice-slot="${esc(entry.key)}" class="fin-attachment-card${index===active?' is-active':''}"><button type="button" role="tab" data-invoice-select="${esc(entry.key)}" aria-selected="${index===active}" tabindex="${index===active?0:-1}" aria-controls="fin-inv-editor"><strong>${t('发票')} ${index+1}</strong><span class="fin-attachment-name" ${hasFile(entry)?'data-i18n-skip':''}>${esc(entry.info?.name||entry.info?.original_name||t('点击选文件或拖入 PDF'))}</span><span class="fin-attachment-action">${entry.busy?t('识别中…'):hasFile(entry)?`${entry.fields.total?esc(money(amount(entry.fields.total))):t('待填写金额')} · ${t('点击预览')}`:t('PDF / JPG / PNG / WebP')}</span></button><button type="button" class="fin-attachment-remove" data-invoice-remove="${esc(entry.key)}" title="${t('移除发票')} ${index+1}" aria-label="${t('移除发票')} ${index+1}">×</button></div>`).join('')+`<button type="button" class="fin-attachment-add" data-invoice-add ${rows.length>=limit?'disabled':''} title="${t('添加发票，最多 20 张')}" aria-label="${t('添加发票，最多 20 张')}"><span aria-hidden="true">＋</span>${t('添加发票')}</button>`;
    $('fin-payment-cards').innerHTML=payments.map((entry,index)=>`<div class="fin-attachment-card fin-payment-card"><div><strong>${t('支付记录')} ${index+1}</strong><span class="fin-attachment-name" data-i18n-skip>${esc(entry.info?.name||entry.info?.original_name||'')}</span></div><button type="button" class="fin-attachment-remove" data-payment-remove="${esc(entry.key)}" title="${t('移除支付记录')} ${index+1}" aria-label="${t('移除支付记录')} ${index+1}">×</button></div>`).join('');
    if(labelsOnly)return;
    $('fin-invoice-name').textContent=rows.filter(entry=>entry.info).map(entry=>entry.info.name||entry.info.original_name).join('、');
    $('fin-payment-name').textContent=payments.map(entry=>entry.info?.name||entry.info?.original_name||'').join('、');
    controls();
  }
  function invoiceLegend(){
    $('fin-inv-legend').textContent=`${t('发票')} ${active+1} · ${t('中国普通发票信息')}`;
  }
  document.addEventListener('site:language',()=>{
    if(!$('finance-dialog').open)return;
    invoiceLegend();
    invoiceCount(rows.filter(hasFile).length);
    renderNotes();
    renderCards(true);
  });
  function showActive(){
    fillValues('fin-inv',rows[active]?.fields);
    invoiceLegend();
    message('fin-inv-warning');renderCards();
  }
  function fill(item){
    stop();resetDrag();pickerKey='';$('fin-inv-confirm').checked=false;editingId=item?.id||'';active=0;
    const byId=new Map((item?.files||[]).map(file=>[file.id,file]));
    rows=invoiceItems(item).map(entry=>row(entry.fields,null,entry.file_id||'',byId.get(entry.file_id)));
    if(!rows.length)rows=(item?.files||[]).filter(file=>file.kind==='invoice').map(file=>row({},null,file.id,file));
    if(!rows.length)rows=[row()];
    payments=(item?.files||[]).filter(file=>file.kind==='payment').map(file=>row({},null,file.id||'',file));
    clearNotes();
    notes=(item?.files||[]).filter(file=>file.kind==='note').map(file=>row({},null,file.id,file));
    renderNotes();showActive();
  }
  function clearNotes(){
    for(const entry of notes)if(entry.url)URL.revokeObjectURL(entry.url);
    notes=[];$('fin-note-images').replaceChildren();
  }
  function renderNotes(){
    $('fin-note-images').innerHTML=notes.map((entry,index)=>{
      if(entry.file&&!entry.url)entry.url=URL.createObjectURL(entry.file);
      const src=entry.url||`/api/finance/applications/${encodeURIComponent(editingId)}/attachment-preview?kind=note&file_id=${encodeURIComponent(entry.file_id)}&page=1&thumbnail=true`;
      return `<div class="fin-note-thumb"><button type="button" data-note-preview="${index}" aria-label="${t('放大备注图片')} ${index+1}"><img src="${esc(src)}" alt="${t('备注图片')} ${index+1}" /></button><button type="button" data-note-remove="${index}" aria-label="${t('移除备注图片')} ${index+1}">×</button></div>`;
    }).join('');
    $('fin-note-add').textContent=t('＋ 添加图片')+` · ${notes.length}/${limit}`;
    $('finance-note-files').disabled=notes.length>=limit;
  }
  $('fin-note-images').addEventListener('click',event=>{
    const button=event.target.closest('button');if(!button)return;
    if(button.hasAttribute('data-note-remove')&&!window.SitePreview?.readOnly){
      const [entry]=notes.splice(Number(button.dataset.noteRemove),1);
      if(entry.url)URL.revokeObjectURL(entry.url);
      renderNotes();changed();
    }else if(button.hasAttribute('data-note-preview')){
      const entry=notes[button.dataset.notePreview];
      window.FinancePreviews?.openFile({kind:'note',file:entry.file,appId:editingId,fileId:entry.file_id,owner:$('finance-dialog'),anchor:button}).catch(error=>message('fin-form-status',error.message));
    }
  });
  async function recognize(entry){
    const seq=editorSeq;if(!entry.file&&!entry.file_id){entry.status='请先选择发票文件';renderCards();return;}
    entry.abort?.abort();const abort=new AbortController();entry.abort=abort;entry.busy=true;entry.status='正在识别发票…';$('fin-inv-confirm').checked=false;renderCards();
    const form=new FormData();if(entry.file)form.set('invoice',entry.file);if(editingId)form.set('app_id',editingId);if(!entry.file&&entry.file_id)form.set('file_id',entry.file_id);
    try{
      const data=await api('/api/finance/invoices/analyze',{method:'POST',body:form,signal:abort.signal});
      if(abort.signal.aborted||seq!==editorSeq||!rows.includes(entry)||!$('finance-dialog').open)return;
      if(data.recognition.multiple){entry.status='单个文件包含多张发票，请拆分文件后上传';return;}
      for(const key of Object.keys(names))if(!entry.touched.has(key))entry.fields[key]=data.recognition.fields[key]||'';
      entry.status=data.duplicate?'该发票已被待审核或已通过的申请占用，不能重复报销':data.recognition.message==='请核对识别信息'?'':data.recognition.message;
      if(rows[active]===entry){fillValues('fin-inv',entry.fields);$('fin-inv-confirm').checked=false;}
      changed();
    }catch(error){if(!abort.signal.aborted&&seq===editorSeq)entry.status=error.message;}
    finally{if(seq===editorSeq&&entry.abort===abort){entry.busy=false;entry.abort=null;renderCards();}}
  }
  function addFiles(kind,files){
    if(window.SitePreview?.readOnly)return;
    sync();
    if(!files.length)return;
    if(files.some(file=>!file.size)){message('fin-form-status','不能上传空文件');return;}
    if(files.some(file=>file.size>10*1024*1024)){message('fin-form-status','单个报销文件不能超过 10 MB');return;}
    if(kind==='note'){
      if(notes.length+files.length>limit){message('fin-form-status','申请备注最多上传 20 张图片');return;}
      if(files.some(file=>fileKind(file)!=='image')){message('fin-form-status','申请备注仅支持 JPG、PNG 或 WebP 图片');return;}
      notes.push(...files.map(file=>row({},file)));renderNotes();
    }else if(kind==='pdf'){
      if(rows.filter(hasFile).length+files.length>limit){message('fin-form-status','每笔申请最多上传 20 张发票');return;}
      const added=files.map(file=>{
        const index=rows.findIndex(entry=>!hasFile(entry));
        const entry=row({},file,'',null,rows[index]?.key);
        if(index<0)rows.push(entry);else rows[index]=entry;
        return entry;
      });
      active=rows.indexOf(added[0]);$('fin-inv-confirm').checked=false;showActive();
      for(const entry of added)recognize(entry);
      $('fin-invoice-cards').children[active].scrollIntoView?.({block:'nearest',inline:'nearest'});
    }else if(kind==='invoice'){
      if(files.length!==1){message('fin-form-status','每个发票窗口只能上传一个文件，请分别提交');return;}
      const index=rows.findIndex(entry=>pickerKey?entry.key===pickerKey:entry===rows[active]&&!hasFile(entry));
      if(index<0)return;
      const file=files[0];
      if(!/\.(pdf|jpe?g|png|webp)$/i.test(file.name)){message('fin-form-status','发票仅支持 PDF、JPG、PNG、WebP');return;}
      rows[index].abort?.abort();rows[index]=row({},file,'',null,rows[index].key);active=index;
      $('fin-inv-confirm').checked=false;showActive();recognize(rows[index]);
    }else{
      if(payments.length+files.length>limit){message('fin-form-status','每笔申请最多上传 20 个支付记录文件');return;}
      payments.push(...files.map(file=>row({},file)));renderCards();
    }
    message('fin-form-status');changed();
  }
  for(const [kind,id] of Object.entries({invoice:'finance-invoice',payment:'finance-payment',note:'finance-note-files'}))$(id).addEventListener('change',event=>{
    addFiles(kind,[...event.target.files]);event.target.value='';pickerKey='';
  });
  $('finance-invoice').addEventListener('cancel',()=>{pickerKey='';});
  $('fin-invoice-cards').addEventListener('click',event=>{
    const add=event.target.closest('[data-invoice-add]');
    if(add){if(rows.length<limit&&!window.SitePreview?.readOnly){sync();rows.push(row());active=rows.length-1;showActive();$('fin-invoice-cards').lastElementChild.scrollIntoView?.({block:'nearest',inline:'nearest'});changed();}return;}
    const select=event.target.closest('[data-invoice-select]'),remove=event.target.closest('[data-invoice-remove]');sync();
    if(select){
      active=rows.findIndex(entry=>entry.key===select.dataset.invoiceSelect);const entry=rows[active];showActive();
      if(hasFile(entry))window.FinancePreviews?.openFile({file:entry.file,appId:editingId,fileId:entry.file_id,owner:$('finance-dialog'),anchor:$('fin-invoice-cards').querySelector(`[data-invoice-select="${entry.key}"]`)}).catch(error=>message('fin-form-status',error.message));
      else if(!window.SitePreview?.readOnly){pickerKey=entry.key;$('finance-invoice').click();}
    }
    if(remove&&!window.SitePreview?.readOnly){const index=rows.findIndex(entry=>entry.key===remove.dataset.invoiceRemove);if(index<0)return;if(hasFile(rows[index]))$('fin-inv-confirm').checked=false;rows[index].abort?.abort();rows.splice(index,1);if(!rows.length)rows=[row()];active=Math.min(active,rows.length-1);showActive();changed();}
  });
  $('fin-invoice-cards').addEventListener('keydown',event=>{
    if(!event.target.matches('[data-invoice-select]')||!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
    event.preventDefault();sync();active=event.key==='Home'?0:event.key==='End'?rows.length-1:(active+(event.key==='ArrowRight'?1:-1)+rows.length)%rows.length;showActive();
    $('fin-invoice-cards').querySelector(`[data-invoice-select="${rows[active].key}"]`).focus();
  });
  $('fin-payment-cards').addEventListener('click',event=>{const button=event.target.closest('[data-payment-remove]');if(button){payments=payments.filter(entry=>entry.key!==button.dataset.paymentRemove);renderCards();changed();}});
  for(const key of Object.keys(names))input('fin-inv',key).addEventListener('input',()=>{format('fin-inv');sync();rows[active].touched.add(key);$('fin-inv-confirm').checked=false;renderCards();});
  $('fin-inv-recognize').addEventListener('click',()=>{sync();rows[active].touched.clear();recognize(rows[active]);});
  // While dragging from the desktop only item MIME types may be available.
  // Recheck the actual files on drop, including extensions for untyped files.
  function fileKind({type='',name=''}){
    const mime=type.toLowerCase();
    if(mime==='application/pdf')return 'pdf';
    if(/^image\/(jpe?g|png|webp)$/.test(mime))return 'image';
    if(!mime||mime==='application/octet-stream'){
      if(!name)return 'unknown';
      if(/\.pdf$/i.test(name))return 'pdf';
      if(/\.(jpe?g|png|webp)$/i.test(name))return 'image';
    }
    return 'unsupported';
  }
  const dropLayer=$('fin-file-drop'),dropTargets=[...dropLayer.querySelectorAll('[data-fin-drop]')];
  let dragExpiry;
  function resetDrag(){
    clearTimeout(dragExpiry);dragDepth=0;dropLayer.hidden=true;
    for(const target of dropTargets)target.classList.remove('is-drop-target');
  }
  function dropOptions(files){
    const kinds=new Set(files.map(fileKind)),manual=!$('fin-manual-expense').hidden;
    if(kinds.has('unsupported'))return {error:'拖放仅支持 PDF、JPG、PNG 或 WebP'};
    if(kinds.has('image')&&kinds.has('pdf'))return {error:'请分开拖入 PDF 和图片'};
    if(kinds.has('pdf')&&manual)return {error:'无发票报销只接受备注图片'};
    if(kinds.has('pdf'))return {prompt:'松开即可添加至发票，已有发票会保留',invoice:rows.filter(hasFile).length};
    if(manual)return {prompt:'将聊天截图拖到申请备注',note:notes.length};
    return {prompt:kinds.has('image')?'将图片拖到对应位置':'PDF 自动添加至发票，图片请拖到下方',payment:payments.length,note:notes.length};
  }
  for(const type of ['dragenter','dragover','dragleave','drop'])document.addEventListener(type,event=>{
    if(!$('finance-dialog').open)return;
    if(type==='dragleave'){if(--dragDepth<=0)resetDrag();return;}
    const transfer=event.dataTransfer;
    if(![...(transfer?.types||[])].includes('Files'))return;
    event.preventDefault();
    if(window.SitePreview?.readOnly||$('finance-form').inert||document.querySelector('dialog[open]:not(#finance-dialog)')){
      resetDrag();transfer.dropEffect='none';return;
    }
    if(type==='dragenter')dragDepth++;
    const files=type==='drop'||transfer.files?.length?[...transfer.files]:[...(transfer.items||[])].filter(item=>item.kind==='file');
    const options=dropOptions(files);
    const kind=options.invoice!==undefined?'invoice':event.target.closest?.('[data-fin-drop]')?.dataset.finDrop;
    if(type==='drop'){
      resetDrag();
      if(options.error){message('fin-form-status',options.error);return;}
      if(options[kind]!==undefined)addFiles(kind==='invoice'?'pdf':kind,files);
      return;
    }
    // External drags can be cancelled without firing dragleave or dragend.
    clearTimeout(dragExpiry);dragExpiry=setTimeout(resetDrag,2000);
    dropLayer.hidden=false;
    const prompt=t(options.error||options.prompt);
    if($('fin-drop-prompt').textContent!==prompt) $('fin-drop-prompt').textContent=prompt;
    for(const target of dropTargets){
      const key=target.dataset.finDrop,used=options[key];
      target.hidden=used===undefined;
      if(target.hidden)continue;
      const full=used+files.length>limit;
      const caption=full?t('超出 20 个文件上限'):`${used} / ${limit}`;
      if(target.querySelector('small').textContent!==caption)target.querySelector('small').textContent=caption;
      target.classList.toggle('is-drop-full',full);
      target.classList.toggle('is-drop-target',key===kind&&!full);
    }
    const untyped=!files.length||files.some(file=>fileKind(file)==='unknown');
    const allowed=kind ? options[kind]!==undefined&&options[kind]+files.length<=limit : untyped&&!options.error;
    transfer.dropEffect=allowed?'copy':'none';
  },true);
  document.addEventListener('pointermove',()=>{if(!dropLayer.hidden)resetDrag();});
  document.addEventListener('dragend',resetDrag);document.addEventListener('keydown',event=>{if(event.key==='Escape')resetDrag();});
  window.addEventListener('blur',resetDrag);window.addEventListener('pagehide',resetDrag);
  $('finance-dialog').addEventListener('close',()=>{stop();resetDrag();clearNotes();pickerKey='';controls();});
  function getFields(){
    sync();
    const uploaded=rows.filter(hasFile);
    if(!uploaded.length)throw new Error(t('请至少上传一张发票文件'));
    if(rows.some(entry=>entry.busy))throw new Error(t('请等待发票识别完成'));
    if(uploaded.reduce((sum,entry)=>sum+amount(entry.fields.total),0)>1000000)throw new Error(t('申请总金额不能超过 10000 元'));
    const incomplete=rows.findIndex(entry=>hasFile(entry)&&(!entry.fields.number||!entry.fields.date||!amount(entry.fields.total)||(entry.fields.number.length!==20&&!entry.fields.code)));
    if(incomplete!==-1){active=incomplete;showActive();throw new Error(t('请补全每张已上传发票的票号、开票日期和价税合计'));}
    if(!$('fin-inv-confirm').checked)throw new Error(t('请核对所有发票信息并勾选确认'));
    if(uploaded.some(entry=>amount(entry.fields.total)>=100000)&&!payments.some(entry=>entry.file?.size>0||entry.info?.size>0))throw new Error(t('若至少一张发票的金额≥1000元，必须提交支付记录'));
    return uploaded.map(entry=>({fields:{...entry.fields},...(entry.file_id?{file_id:entry.file_id}:{})}));
  }
  function draft(){sync();return {invoices:rows.map(entry=>({key:entry.key,file_id:entry.file_id,fields:{...entry.fields}})),payments:payments.map(entry=>({key:entry.key,file_id:entry.file_id})),notes:notes.map(entry=>({key:entry.key,file_id:entry.file_id}))};}
  function restoreDraft(fields,files){
    stop();resetDrag();pickerKey='';$('fin-inv-confirm').checked=false;const old=new Map([...rows,...payments,...notes].map(entry=>[entry.file_id,entry]));active=0;
    if(fields.invoices)rows=fields.invoices.map(entry=>row(entry.fields,files['invoice:'+entry.key]||null,entry.file_id,old.get(entry.file_id)?.info,entry.key));
    else rows=[row(fields.invoice_fields,files.invoice||null,rows[0]?.file_id||'',rows[0]?.info,'invoice')];
    if(!rows.length)rows=[row()];
    if(fields.payments)payments=fields.payments.map(entry=>row({},files['payment:'+entry.key]||null,entry.file_id,old.get(entry.file_id)?.info,entry.key));
    else if(files.payment)payments=[row({},files.payment,'',null,'payment')];
    if(fields.notes){
      clearNotes();
      notes=fields.notes.map(entry=>row({},files['note:'+entry.key]||null,entry.file_id,entry.file_id?old.get(entry.file_id)?.info:null,entry.key)).filter(hasFile);
      renderNotes();
    }
    showActive();
  }
  function breakdown(item){
    const invoices=invoiceItems(item);if(!invoices.length)return '';
    return `<section class="fin-invoice-breakdown"><h4>${t('发票金额明细')}</h4><div class="table-wrap"><table><thead><tr><th>${t('发票')}</th><th>${t('发票号码')}</th><th>${t('开票日期')}</th><th class="fin-money">${t('价税合计（元）')}</th></tr></thead><tbody>${invoices.map((entry,index)=>`<tr><td data-ui-text>${t('发票')} ${index+1}</td><td data-i18n-skip>${esc(entry.fields.number)}</td><td data-i18n-skip>${esc(entry.fields.date)}</td><td class="fin-money">${esc(money(amount(entry.fields.total)))}</td></tr>`).join('')}</tbody><tfoot><tr><th colspan="3">${t('合计金额')} · ${invoices.length} ${t('张发票')}</th><td class="fin-money">${esc(money(item.amount_cents??invoices.reduce((sum,entry)=>sum+amount(entry.fields.total),0)))}</td></tr></tfoot></table></div></section>`;
  }
  const fieldList=fields=>`<dl class="fin-invoice-details">${Object.entries(names).map(([key,label])=>`<div><dt>${esc(t(label))}</dt><dd data-i18n-skip>${esc(fields?.[key]||'—')}</dd></div>`).join('')}</dl>`;
  const selectedInvoice=()=>invoiceItems(current).find(entry=>entry.file_id===checkFile);
  function renderCheck(item,records){
    checks=records;
    const files=(item.files||[]).filter(file=>file.kind==='invoice');
    const choices=files.length?files:invoiceItems(item).map(entry=>({id:entry.file_id}));
    if(!choices.some(file=>file.id===checkFile))checkFile=choices[0]?.id||'';
    $('fin-check-picker').innerHTML=choices.map((file,index)=>`<option value="${esc(file.id)}">${t('发票')} ${index+1}${file.original_name?' · '+esc(file.original_name):''}</option>`).join('');
    $('fin-check-picker').value=checkFile;$('fin-check-picker-label').hidden=choices.length<=1;
    const invoice=selectedInvoice(),verification=invoice?.verification;
    $('fin-check-summary').innerHTML=`<p data-i18n-skip>${esc(item.username)} · ${esc(item.project)} · v${item.version}</p>${invoice?fieldList(invoice.fields):`<p>${esc(t('历史申请尚未录入票面信息'))}</p>`}<p class="fin-invoice-result">${esc(t(verification?results[verification.status]:'待税务查验'))}${verification?.created_at?` · ${esc(t('人工登记'))} · <span data-i18n-skip>${esc(verification.actor_name)} · ${esc(new Date(verification.created_at).toLocaleString(document.documentElement.lang))}</span>`:''}</p>${verification?.note?`<p data-i18n-skip>${esc(verification.note)}</p>`:''}<div class="actions"><a href="/api/finance/applications/${encodeURIComponent(item.id)}/download?kind=invoice${checkFile?'&file_id='+encodeURIComponent(checkFile):''}">${esc(t('下载发票'))} ↓</a></div>`;
    $('fin-invoice-check-form').hidden=!admin;$('fin-check-legacy').hidden=!!invoice||!admin;
    for(const node of $('fin-check-legacy').querySelectorAll('input'))node.disabled=!!invoice||!admin;
    if(!invoice&&admin)fillValues('fin-check',{});
    $('fin-check-result').value='';$('fin-check-note').value='';
    $('fin-check-history').innerHTML=checks.filter(check=>!checkFile||check.file_id===checkFile||!choices.some(file=>file.id===check.file_id)).map(check=>`<article class="fin-event"><strong>${esc(t('人工登记'))} · ${esc(t(results[check.status]))}</strong><small data-i18n-skip>${esc(check.actor_name)} · ${esc(new Date(check.created_at).toLocaleString(document.documentElement.lang))} · v${check.version}</small><p data-i18n-skip>${esc(check.fields.number)} · ${esc(check.note)}</p>${check.file_id!==invoice?.file_id?`<small>${esc(t('历史发票附件'))}</small>`:''}</article>`).join('')||`<p class="fin-secondary">${esc(t('暂无税务查验记录'))}</p>`;
  }
  $('fin-check-picker').addEventListener('change',()=>{if(current){checkFile=$('fin-check-picker').value;renderCheck(current,checks);}});
  async function open(appId){
    detailAbort?.abort();const abort=new AbortController(),seq=++detailSeq;detailAbort=abort;current=null;
    $('fin-check-save').disabled=false;$('fin-check-recognize').disabled=false;
    $('fin-check-summary').replaceChildren();$('fin-check-history').replaceChildren();$('fin-invoice-check-form').hidden=true;
    message('fin-check-status','加载中…');if(!$('fin-invoice-dialog').open)$('fin-invoice-dialog').showModal();
    try{
      const data=await api(`/api/finance/applications/${encodeURIComponent(appId)}/invoice`,{signal:abort.signal});
      if(abort.signal.aborted||seq!==detailSeq||!$('fin-invoice-dialog').open)return;
      current=data.item;renderCheck(current,data.checks);message('fin-check-status');
    }catch(error){if(!abort.signal.aborted&&seq===detailSeq)message('fin-check-status',error.message);}
  }
  $('view-finance').addEventListener('click',event=>{const button=event.target.closest('[data-invoice-check]');if(button)open(button.dataset.invoiceCheck);});
  $('fin-check-refresh').addEventListener('click',()=>{if(current)open(current.id);});
  $('fin-check-copy').addEventListener('click',async()=>{
    if(!current)return;
    const fields=selectedInvoice()?.fields||values('fin-check');
    try{await navigator.clipboard.writeText(Object.entries(names).map(([key,label])=>t(label)+': '+(fields[key]||'—')).join('\n'));message('fin-check-status','查验信息已复制');}
    catch{message('fin-check-status','请选中票面信息手动复制');}
  });
  for(const key of ['number','code'])input('fin-check',key).addEventListener('input',()=>format('fin-check'));
  $('fin-check-recognize').addEventListener('click',async()=>{
    if(!current)return;const item=current,seq=detailSeq,selected=checkFile;const form=new FormData();form.set('app_id',item.id);if(selected)form.set('file_id',selected);$('fin-check-recognize').disabled=true;message('fin-check-status','正在本地识别发票…');
    try{const data=await api('/api/finance/invoices/analyze',{method:'POST',body:form,signal:detailAbort.signal});if(seq===detailSeq&&checkFile===selected&&$('fin-invoice-dialog').open){for(const key of Object.keys(names))if(!input('fin-check',key).value)input('fin-check',key).value=data.recognition.fields[key]||'';format('fin-check');message('fin-check-status',data.recognition.message);}}
    catch(error){if(seq===detailSeq&&error.name!=='AbortError')message('fin-check-status',error.message);}
    finally{if(seq===detailSeq)$('fin-check-recognize').disabled=false;}
  });
  $('fin-invoice-check-form').addEventListener('submit',async event=>{
    event.preventDefault();if(!current||$('fin-check-save').disabled)return;
    const item=current,seq=detailSeq;$('fin-check-save').disabled=true;message('fin-check-status');
    try{
      const invoice=selectedInvoice();
      const payload={status:$('fin-check-result').value,note:$('fin-check-note').value,version:item.version,revision:invoice?.verification.revision||0};
      if(checkFile)payload.file_id=checkFile;
      if(!invoice)payload.fields=values('fin-check');
      await api(`/api/admin/finance/applications/${encodeURIComponent(item.id)}/invoice/verify`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:detailAbort.signal});
      if(seq!==detailSeq||!$('fin-invoice-dialog').open)return;
      document.dispatchEvent(new CustomEvent('finance:changed'));await open(item.id);if(current?.id===item.id&&$('fin-invoice-dialog').open)message('fin-check-status','查验结果已登记，审批状态未更改');
    }catch(error){if(seq===detailSeq&&error.name!=='AbortError')message('fin-check-status',error.message);}
    finally{if(seq===detailSeq)$('fin-check-save').disabled=false;}
  });
  $('fin-invoice-dialog').addEventListener('close',()=>{detailAbort?.abort();detailSeq++;current=null;$('fin-check-save').disabled=false;$('fin-check-recognize').disabled=false;$('fin-check-summary').replaceChildren();$('fin-check-history').replaceChildren();$('fin-invoice-check-form').reset();});
  window.addEventListener('hashchange',()=>{if(location.hash!=='#view-finance'){if($('fin-invoice-dialog').open)$('fin-invoice-dialog').close();}});
  return {start(value){admin=value;},fill,getFields,draft,restoreDraft,breakdown,
    files(kind){return ({invoice:rows,payment:payments,note:notes}[kind]).filter(entry=>entry.file).map(entry=>({key:entry.key,file:entry.file}));},
    noteIds(){return notes.filter(entry=>entry.file_id).map(entry=>entry.file_id);},
    paymentIds(){return payments.filter(entry=>entry.file_id).map(entry=>entry.file_id);},
    summary(item){if(item.application_type==='no_invoice')return '';const invoices=invoiceItems(item),status=invoices.length&&invoices.every(entry=>entry.verification?.status==='verified')?'verified':invoices.length===1?invoices[0].verification?.status||'unverified':'unverified';return `<button type="button" class="fin-link fin-invoice-check-link" data-invoice-check="${esc(item.id)}">${invoices.length>1?invoices.filter(entry=>entry.verification?.status==='verified').length+'/'+invoices.length+' '+t('张已查验'):esc(t(results[status]))}</button>`;}};
})();
