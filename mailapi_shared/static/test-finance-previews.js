/* Finance attachment thumbnails share an independent full-screen PhotoSwipe layer. */
window.FinancePreviews = (() => {
  const dialog=document.getElementById('fin-detail-dialog'),t=value=>window.SiteLanguage?.t(value)||value;
  const layer=document.createElement('dialog');layer.id='fin-invoice-viewer';layer.setAttribute('aria-label',t('发票大图'));document.body.append(layer);
  let abort=null,sequence=0,gallery=null,library=null,localUrl='';
  function releaseUrl(){if(localUrl){URL.revokeObjectURL(localUrl);localUrl='';}}
  function closeViewer(){const shown=gallery;gallery=null;shown?.destroy();if(layer.open)layer.close();releaseUrl();}
  function reset(){sequence++;abort?.abort();abort=null;closeViewer();}
  function tapImage(point,event){if(event.target.classList.contains('pswp__img'))this.currSlide?.toggleZoom(point);else this.close();}
  function loadViewer(){
    return library ||= window.PagePerformance.loadScript('/static/vendor/photoswipe/photoswipe.js')
      .then(()=>window.PhotoSwipe).catch(error=>{library=null;throw error;});
  }
  async function showGallery(pages,index,labels,owner,anchor,seq){
    const Viewer=await loadViewer();if(seq!==sequence||!owner.open||gallery)return;
    const reduced=window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const shown=new Viewer({dataSource:pages.map(page=>({...page,alt:t(labels.full)})),index,appendToEl:layer,bgOpacity:.8,
      initialZoomLevel:'fit',secondaryZoomLevel:zoom=>Math.max(1,zoom.fit*2),
      getViewportSizeFn:()=>({x:layer.clientWidth,y:layer.clientHeight}),padding:{top:56,bottom:24,left:16,right:16},
      imageClickAction:'zoom',bgClickAction:'close',tapAction:tapImage,doubleTapAction:tapImage,clickToCloseNonZoomable:false,
      returnFocus:true,showAnimationDuration:0,hideAnimationDuration:reduced?0:160,
      closeTitle:t('关闭大图'),zoomTitle:t('放大或缩小'),arrowPrevTitle:t('上一页'),arrowNextTitle:t('下一页'),errorMsg:t(labels.error)});
    gallery=shown;shown.on('destroy',()=>{if(gallery===shown){gallery=null;if(layer.open)layer.close();releaseUrl();}if(anchor?.isConnected&&owner.open)anchor.focus();});
    layer.setAttribute('aria-label',t(labels.full));layer.showModal();shown.init();
  }
  async function openFile({file,appId,fileId,owner,anchor,kind='invoice'}){
    reset();const seq=sequence,labels=kind==='note'?{full:'备注图片',error:'备注图片加载失败'}:{full:'发票大图',error:'发票预览加载失败，请重新选择文件'};
    if(!owner.open)return;
    try{
      let pages;
      if(file){
        if(/\.pdf$/i.test(file.name)){
          const request=new AbortController();abort=request;const form=new FormData();form.set('invoice',file);
          const response=await fetch('/api/finance/invoices/preview',{method:'POST',body:form,cache:'no-store',signal:request.signal});
          const data=await response.json();if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:labels.error);pages=data.pages;
        }else{
          localUrl=URL.createObjectURL(file);const image=new Image();image.src=localUrl;await image.decode();
          pages=[{src:localUrl,width:image.naturalWidth,height:image.naturalHeight}];
        }
      }else{
        const request=new AbortController();abort=request;
        const response=await fetch(`/api/finance/applications/${encodeURIComponent(appId)}/attachment-preview?kind=${kind}&file_id=${encodeURIComponent(fileId)}`,{cache:'no-store',signal:request.signal});
        const data=await response.json();if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:labels.error);pages=data.pages;
      }
      if(seq===sequence&&owner.open)await showGallery(pages,0,labels,owner,anchor,seq);
    }catch(error){if(seq===sequence&&owner.open){closeViewer();throw new Error(t(error.name==='AbortError'?labels.error:error.message||labels.error));}}
  }
  async function render(item,event){
    reset();const host=document.getElementById('fin-detail-previews');
    if(!host)return;
    host.replaceChildren();
    const request=new AbortController(),seq=sequence;abort=request;
    const kinds=['invoice','payment','note'].filter(kind=>item?.files?.some(file=>file.kind===kind));
    if(!kinds.length){host.textContent=t('未上传附件');return;}
    const tabs=document.createElement('div');tabs.className='fin-preview-tabs';tabs.setAttribute('role','tablist');tabs.setAttribute('aria-label',t('申请附件'));host.append(tabs);
    const panels=[];
    for(const kind of kinds){
      const tab=document.createElement('button');tab.type='button';tab.id='fin-preview-tab-'+kind;tab.setAttribute('role','tab');tab.textContent=t({invoice:'发票',payment:'支付记录',note:'备注图片'}[kind]);tab.setAttribute('aria-controls','fin-preview-panel-'+kind);tabs.append(tab);
      const section=document.createElement('section');section.id='fin-preview-panel-'+kind;section.className='fin-preview-panel';section.setAttribute('role','tabpanel');section.setAttribute('aria-labelledby',tab.id);section.tabIndex=0;host.append(section);panels.push({tab,section,kind});
      tab.addEventListener('click',()=>select(kind));
      tab.addEventListener('keydown',event=>{
        if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
        event.preventDefault();const index=kinds.indexOf(kind),next=event.key==='Home'?0:event.key==='End'?kinds.length-1:(index+(event.key==='ArrowRight'?1:-1)+kinds.length)%kinds.length;
        select(kinds[next]);panels[next].tab.focus();
      });
    }
    function select(kind){for(const panel of panels){const active=panel.kind===kind;panel.section.hidden=!active;panel.tab.setAttribute('aria-selected',String(active));panel.tab.tabIndex=active?0:-1;}}
    select(kinds[0]);
    await Promise.all(panels.map(async({section,kind})=>{
      const files=item.files.filter(file=>file.kind===kind);
      for(const [index,file] of files.entries()){
        if(request.signal.aborted||seq!==sequence)return;
        const attachment=document.createElement('article');attachment.className='fin-preview-attachment';section.append(attachment);
        await renderAttachment(attachment,item,event,kind,seq,request,file,index,files.length);
      }
    }));
  }
  async function renderAttachment(host,item,event,kind,seq,request,file,index,count){
    const labels=kind==='note'?{heading:'备注图片',loading:'正在加载备注图片…',zoom:'放大备注图片',thumbnail:'备注图片缩略图',full:'备注图片大图',error:'备注图片加载失败，请下载原文件查看'}:kind==='payment'?{heading:'支付记录预览',loading:'正在加载支付记录预览…',zoom:'放大支付记录',thumbnail:'支付记录缩略图',full:'支付记录大图',error:'支付记录预览加载失败，请下载原文件查看'}:
      {heading:'发票预览',loading:'正在加载发票预览…',zoom:'放大发票',thumbnail:'发票缩略图',full:'发票大图',error:'发票预览加载失败，请下载原文件查看'};
    const heading=document.createElement('h4');heading.textContent=t(labels.heading)+(count>1?` · ${index+1} / ${count}`:'');host.append(heading);
    if(count>1){const name=document.createElement('p');name.className='fin-secondary';name.textContent=file.original_name;host.append(name);}
    const status=document.createElement('p');status.className='fin-secondary';status.setAttribute('role','status');
    status.textContent=t(labels.loading);host.append(status);
    try{
      const response=await fetch(`/api/finance/applications/${encodeURIComponent(item.id)}/attachment-preview?kind=${kind}${event?'&event_id='+encodeURIComponent(event.id):''}${count>1?'&file_id='+encodeURIComponent(file.id):''}`,{cache:'no-store',signal:request.signal});
      const data=await response.json();if(!response.ok)throw new Error(typeof data.detail==='string'?t(data.detail):t(labels.error));
      if(request.signal.aborted||seq!==sequence||!dialog.open)return;
      const grid=document.createElement('div');grid.className='fin-invoice-thumbnails';host.append(grid);
      data.pages.forEach((page,index)=>{
        const button=document.createElement('button');button.type='button';button.className='fin-invoice-thumbnail';
        button.setAttribute('aria-label',`${t(labels.zoom)} · ${index+1} / ${data.pages.length}`);
        const image=document.createElement('img');image.src=kind==='note'?(page.thumbnail||page.src):page.src;image.alt=`${t(labels.thumbnail)} · ${index+1}`;image.loading='lazy';image.decoding='async';
        image.addEventListener('error',()=>{if(seq===sequence)status.textContent=t(labels.error);});
        const caption=document.createElement('span');caption.textContent=`${t('点击放大')} · ${index+1} / ${data.pages.length}`;
        button.append(image,caption);grid.append(button);
        button.addEventListener('click',async()=>{
          try{
            await showGallery(data.pages,index,labels,dialog,button,seq);
          }catch{if(seq===sequence){closeViewer();status.textContent=t('大图加载失败，请下载原文件查看');}}
        });
      });
      status.textContent=t(data.pages.length>1?'点击缩略图查看大图，可放大和翻页':'点击缩略图查看大图，可放大查看');
    }catch(error){if(!request.signal.aborted&&seq===sequence)status.textContent=error.message;}
  }
  layer.addEventListener('cancel',event=>{if(gallery){event.preventDefault();gallery.close();}});
  layer.addEventListener('close',()=>{if(!layer.open)closeViewer();});
  dialog.addEventListener('close',reset);document.getElementById('finance-dialog').addEventListener('close',reset);window.addEventListener('pagehide',reset);
  return {render,reset,openFile};
})();
