/* The administrator works with stations, keys and models; ledger links stay internal. */
window.ApiStationsView=(()=>{
  const $=id=>document.getElementById(id),base='/api/admin/api2api/operations/stations';
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let ui,items=[],selected=null,feedback='';
  const token=()=>crypto.randomUUID().replaceAll('-','');
  const current=()=>items.find(row=>row.id===selected);
  const priceLabel=model=>{
    const rule=model.price?.rule;if(!rule || rule.mode==='unpriced')return '计价待确认';
    if(rule.mode==='subscription')return 'Coding Plan 套餐';
    if(rule.mode==='request')return `¥${rule.request_price} / 次`;
    if(rule.mode==='token'&&rule.tiers.length===1){const r=rule.tiers[0].rates;return `输入 ¥${r.input} · 输出 ¥${r.output} / 百万 Token`;}
    return '分档 / 分时计价';
  };
  function render(){
    const station=current(),query=$('api-station-search').value.trim().toLowerCase();
    $('api-station-list').hidden=!!station;$('api-station-detail').hidden=!station;
    $('api-station-search').closest('label').hidden=!!station;
    $('api-station-heading').toggleAttribute('data-i18n-skip',!!station);
    $('api-station-heading').textContent=station?station.name:'上游中转站';
    $('api-station-add').hidden=!!station;
    if(!station){
      const visible=items.filter(row=>[row.name,row.base_url,...row.models.map(m=>m.name)].join(' ').toLowerCase().includes(query));
      $('api-station-list').innerHTML=visible.map(row=>`<button type="button" class="api-station-card" data-station-open="${esc(row.id)}"><span class="api-station-symbol" aria-hidden="true">${esc(Array.from(row.name).slice(0,1).join(''))}</span><strong data-i18n-skip>${esc(row.name)}</strong><small>${row.keys.length} 把 API Key · ${row.models.length} 个模型</small><span class="api-station-card-url">${esc(row.base_url||row.website||row.models[0]?.base_url||'进入后配置')}</span><span class="api-station-arrow" aria-hidden="true">→</span></button>`).join('')||'<div class="api-station-empty"><strong>添加你的第一个中转站</strong><p>填写中转站名称，进入后添加 API Key 和模型。</p></div>';
      return;
    }
    $('api-station-detail').innerHTML=`<div class="api-station-detail-bar"><button type="button" class="api-link" data-station-back>← 全部中转站</button><div class="api-actions"><button type="button" data-station-edit>编辑中转站</button>${station.quote_account?'<button type="button" data-station-quotes>报价与历史</button>':''}</div></div>
      ${feedback?`<p class="api-station-feedback" role="status">${esc(feedback)}</p>`:''}
      ${station.errors.length?`<div class="api-station-warning" role="status"><span>${esc(station.errors[0].error)}</span><button type="button" data-station-apply>重新应用连接</button></div>`:''}
      <section class="api-station-section" aria-labelledby="api-station-keys-title"><div class="api-card-heading"><div><h4 id="api-station-keys-title">上游 API Key</h4><p>填写此中转站提供的密钥，可选择它能调用的模型。</p></div><div class="api-actions"><button type="button" data-station-bulk-keys>批量添加 Key</button><button type="button" class="primary" data-station-new-key>＋ 添加 API Key</button></div></div><div class="api-station-key-list">${station.keys.map((key,index)=>`<article class="api-station-key-row" data-item-action="[data-station-key]" title="编辑上游 API Key"><span class="api-station-key-index">${index+1}</span><div class="api-station-key-name"><strong><button type="button" class="api-link" data-station-key="${key.id}" aria-haspopup="dialog" title="编辑上游 API Key"><span data-i18n-skip>${esc(key.name)}</span></button></strong><span class="api-station-secret" aria-label="密钥已安全保存">••••••••••••••••</span><small>${key.enabled?'启用':'停用'} · ${station.models.filter(m=>m.key_ids.includes(key.id)).length} 个模型</small></div><div class="api-actions"><button type="button" data-station-key-toggle="${key.id}">${key.enabled?'停用':'启用'}</button></div></article>`).join('')||'<p class="api-empty">还没有 API Key，先添加一把上游密钥。</p>'}</div></section>
      <section class="api-station-section" aria-labelledby="api-station-models-title"><div class="api-card-heading"><div><h4 id="api-station-models-title">模型</h4><p>每个模型设置自己的地址、model name 和计价。</p></div><div class="api-actions"><button type="button" data-station-new-model>手动添加</button><button type="button" class="primary" data-station-import>获取模型 / 批量接入</button></div></div><div class="api-station-model-grid">${station.models.map(model=>`<article class="api-station-model-card" data-item-action="[data-station-model]" title="编辑模型与计价"><header><strong><button type="button" class="api-link" data-station-model="${model.id}" aria-haspopup="dialog" title="编辑模型与计价"><span data-i18n-skip>${esc(model.name)}</span></button></strong><span class="api-tag">${model.enabled?'启用':'停用'}</span></header><dl><div><dt>Base URL</dt><dd title="${esc(model.base_url)}">${esc(model.base_url)}</dd></div><div><dt>model name</dt><dd data-i18n-skip>${esc(model.upstream_model)}</dd></div><div><dt>API Key</dt><dd ${model.key_ids.length?'data-i18n-skip':''}>${esc(model.key_ids.map(id=>station.keys.find(k=>k.id===id)?.name).filter(Boolean).join('、')||'未选择')}</dd></div></dl><p class="api-station-price">${esc(priceLabel(model))}</p></article>`).join('')||'<p class="api-empty">添加模型后，用户即可使用本站 Key 和统一 Base URL 调用。</p>'}</div></section>`;
  }
  function choices(name,rows,selected){return `<fieldset class="api-station-choices"><legend>${name==='key'?'使用哪些 API Key':'可调用模型'}</legend>${rows.length?rows.map(row=>`<label class="api-checkbox"><input type="checkbox" name="station-${name}" value="${row.id}" ${selected.includes(row.id)?'checked':''}><span data-i18n-skip>${esc(row.name)}</span>${row.enabled===false||row.enabled===0?'（已停用）':''}</label>`).join(''):'<p class="api-hint">模型稍后添加，API Key 可以先保存。</p>'}</fieldset>`;}
  const chosen=name=>[...$('api-ops-form').querySelectorAll(`[name="station-${name}"]:checked`)].map(node=>node.value);
  async function save(path,method,payload){
    const response=await ui.request(path,method,payload);feedback=response.errors?.length?response.errors.join(' '):'已保存';
    if(response.id&&path===base)selected=response.id;
    return response;
  }
  function stationEditor(){
    const station=current(),request_id=token();
    ui.open(station?'编辑中转站':'添加中转站',ui.field('中转站名称','name',station?.name||'','text','required maxlength="80" placeholder="例如：七七 AI"')+ui.field('默认 Base URL（可选）','base_url',station?.base_url||station?.website||'','text','placeholder="https://api.example.com/v1"')+'<p class="api-hint">模型可以使用不同的 Base URL；名称和网址可自由填写。</p>',async()=>{
      await save(base+(station?'/'+station.id:''),station?'PUT':'POST',{...ui.values(),request_id,...(station?{revision:station.revision}:{})});
    });
  }
  function keyEditor(id){
    const station=current(),key=station.keys.find(k=>k.id===id),request_id=token();
    const selectedModels=key?station.models.filter(m=>m.key_ids.includes(id)).map(m=>m.id):station.models.map(m=>m.id);
    ui.open(key?'编辑上游 API Key':'添加上游 API Key',ui.field('名称','name',key?.name||`Key ${station.keys.length+1}`,'text','required maxlength="120"')+ui.field(key?'API Key（留空保留原密钥）':'API Key','api_key','','password',`${key?'':'required'} autocomplete="new-password"`)+choices('model',station.models,selectedModels)+ui.check('启用此 Key','enabled',key?!!key.enabled:true),async()=>{
      const v=ui.values();await save(`${base}/${station.id}/keys${key?'/'+id:''}`,key?'PUT':'POST',{name:v.name,api_key:v.api_key,model_ids:chosen('model'),enabled:ui.checked('enabled'),revision:station.revision,request_id});
    });
  }
  function modelEditor(id){
    const station=current(),model=station.models.find(m=>m.id===id),request_id=token();
    if(!station.keys.length){ui.notice('请先添加一把 API Key，再添加模型。');return;}
    const rule=model?.price?.rule,rates=rule?.mode==='token'&&rule.tiers.length===1?rule.tiers[0].rates:{};
    const mode=rule?.mode||'unpriced',advanced=rule?.mode==='scheduled'||(rule?.tiers?.length||0)>1;
    const types=[[1,'OpenAI 兼容'],[14,'Anthropic Messages'],[24,'Gemini']];
    if(model&&![1,14,24].includes(model.type))types.push([model.type,'现有专用协议（保留）']);
    ui.open(model?'编辑模型与计价':'添加模型',
      ui.field('model name','upstream_model',model?.upstream_model||'','text','required maxlength="120" placeholder="复制中转站提供的模型 ID"')+
      ui.field('Base URL','base_url',model?.base_url||station.base_url||station.website||'','text','required placeholder="https://api.example.com/v1"')+
      choices('key',station.keys,model?.key_ids||station.keys.map(k=>k.id))+
      `<fieldset class="api-station-pricing"><legend>计价</legend>${ui.select('计价方式','price_mode',[['unpriced','暂未确认价格'],['token','按 Token 计价'],['request','按次计价'],['subscription','Coding Plan 套餐'],...(advanced?[['advanced','保留分档 / 分时计价']]:[])],advanced?'advanced':mode)}<div id="api-station-token-rates" class="api-ops-grid">${ui.field('输入（元 / 百万 Token）','input',rates.input??'','number','min="0" step="any"')}${ui.field('输出（元 / 百万 Token）','output',rates.output??'','number','min="0" step="any"')}${ui.field('缓存读取（可选）','cache_read',rates.cache_read??'','number','min="0" step="any"')}${ui.field('缓存写入 5 分钟（可选）','cache_write_5m',rates.cache_write_5m??'','number','min="0" step="any"')}${ui.field('缓存写入 1 小时（可选）','cache_write_1h',rates.cache_write_1h??'','number','min="0" step="any"')}</div><div id="api-station-request-rate">${ui.field('每次请求（元）','request_price',rule?.request_price??'','number','min="0" step="any"')}</div>${ui.field('价格依据（可选）','source',model?.price?.source?.replace(/^手动确认 · /,'')||'','text','maxlength="1800" placeholder="报价链接或说明"')}<p class="api-hint">未知价格不会记成 0 元；套餐月费不拆成每次调用费用。</p></fieldset>`+
      `<details class="api-station-advanced"><summary>接口与模型名称设置</summary>${ui.select('接口协议','type',types,model?.type||1)}${ui.field('本站调用的模型名称（默认与上游相同）','name',model?.name||'','text','maxlength="120"')}</details>`+
      ui.check('启用此模型','enabled',model?!!model.enabled:true),async()=>{
        const v=ui.values();let price=null;
        if(v.price_mode==='token'){
          if(v.input===''||v.output==='')throw new Error('请填写输入和输出单价。');
          price={mode:'token',tiers:[{max_input_tokens:null,rates:Object.fromEntries(['input','output','cache_read','cache_write_5m','cache_write_1h'].filter(k=>v[k]!=='').map(k=>[k,v[k]]))}]};
        }else if(v.price_mode==='request'){
          if(v.request_price==='')throw new Error('请填写每次请求的价格。');price={mode:'request',request_price:v.request_price};
        }else if(v.price_mode==='subscription')price={mode:'subscription'};
        else if(v.price_mode==='unpriced'&&model?.price)throw new Error('此模型已有报价；请保留或修订价格。');
        await save(`${base}/${station.id}/models${model?'/'+id:''}`,model?'PUT':'POST',{
          name:v.name.trim()||v.upstream_model.trim(),upstream_model:v.upstream_model,base_url:v.base_url,type:Number(v.type),
          key_ids:chosen('key'),rule:price,source:v.source,enabled:ui.checked('enabled'),revision:station.revision,request_id});
      });
    const update=()=>{const mode=ui.values().price_mode;$('api-station-token-rates').hidden=mode!=='token';$('api-station-request-rate').hidden=mode!=='request';};
    $('api-ops-form').elements.price_mode.addEventListener('change',update);update();
  }
  async function handle(event){
    const button=event.target.closest('button');if(!button||!ui)return;const d=button.dataset;
    try{
      if(d.stationOpen){selected=d.stationOpen;feedback='';render();}
      if(d.stationBack!==undefined){selected=null;feedback='';render();}
      if(d.stationAdd!==undefined||d.stationEdit!==undefined)stationEditor();
      if(d.stationNewKey!==undefined||d.stationKey)keyEditor(d.stationKey);
      if(d.stationNewModel!==undefined||d.stationModel)modelEditor(d.stationModel);
      if(d.stationQuotes!==undefined)await ui.prices(current().quote_account.id);
      if(d.stationApply!==undefined){button.disabled=true;await save(`${base}/${selected}/apply`,'POST',{});await ui.refresh();}
      if(d.stationKeyToggle){
        const station=current(),key=station.keys.find(k=>k.id===d.stationKeyToggle);button.disabled=true;
        await save(`${base}/${station.id}/keys/${key.id}`,'PUT',{name:key.name,api_key:'',enabled:!key.enabled,model_ids:station.models.filter(m=>m.key_ids.includes(key.id)).map(m=>m.id),revision:station.revision,request_id:token()});await ui.refresh();
      }
    }catch(error){ui.notice(error.message);}finally{if(button.isConnected)button.disabled=false;}
  }
  return {init(toolkit){ui=toolkit;window.ApiStationImport?.init({...toolkit,current,setFeedback:value=>{feedback=value;}});$('view-api2api').addEventListener('click',handle);$('api-station-search').addEventListener('input',render);},
    async refresh(){const result=await ui.request(base);items=result.items;if(!current())selected=null;render();},
    get selected(){return selected;}};
})();
