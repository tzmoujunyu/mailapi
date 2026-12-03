/* Directory discovery never invokes a model. A preview is required before saving. */
window.ApiStationImport=(()=>{
  const $=id=>document.getElementById(id),base='/api/admin/api2api/operations/stations';
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const protocols=[[1,'OpenAI 兼容'],[14,'Anthropic Messages'],[24,'Gemini']];
  let ui,station,preview=null,rows=[],page=1,version=0,abort=null,writeToken='';
  const token=()=>crypto.randomUUID().replaceAll('-','');
  const say=value=>{$('api-ops-status').textContent=value;};
  const keys=()=>[...$('api-ops-form').querySelectorAll('[name="import_key"]:checked')].map(node=>node.value);
  function query(){const v=ui.values();return {base_url:v.import_base,type:Number(v.import_type),mode:v.import_mode||'auto',billing_group:v.import_group||'',content:v.import_content||'',key_ids:keys()};}
  const signature=()=>JSON.stringify(query());
  const matches=()=>{const q=$('api-import-search').value.trim().toLowerCase();return rows.filter(row=>`${row.name} ${row.upstream_model} ${row.note}`.toLowerCase().includes(q));};
  function price(row){
    const rule=row.current_price?.rule||row.rule;
    if(!rule||rule.mode==='unpriced')return '价格待确认';
    if(rule.mode==='subscription')return 'Coding Plan 套餐';
    if(rule.mode==='request')return `¥${rule.request_price} / 次`;
    if(rule.mode==='token'&&rule.tiers.length===1)return `输入 ¥${rule.tiers[0].rates.input} · 输出 ¥${rule.tiers[0].rates.output} / 百万 Token`;
    return '分档 / 分时价格，需核对';
  }
  function render(){
    if(!$('api-import-preview'))return;
    const found=matches(),pages=Math.max(1,Math.ceil(found.length/30));page=Math.max(1,Math.min(page,pages));
    const count=rows.filter(row=>row.selected).length;
    $('api-import-count').textContent=`已选择 ${count} / 200 · 找到 ${found.length} 个模型`;
    $('api-import-page').textContent=`${page} / ${pages}`;$('api-import-prev').disabled=page<=1;$('api-import-next').disabled=page>=pages;
    $('api-ops-save').disabled=!count||!preview||preview.signature!==signature();
    $('api-ops-save').textContent=count?`接入所选 ${count} 个模型`:'请选择模型';
    $('api-import-preview').innerHTML=found.slice((page-1)*30,page*30).map(row=>{
      const i=rows.indexOf(row),state={new:'新增',existing:'已接入 · 保留配置',changed:'地址或协议有变化',conflict:'需单独处理'}[row.state]||'新增';
      return `<article class="api-import-row"><div class="api-import-row-heading"><label class="api-checkbox"><input type="checkbox" data-import-select="${i}" ${row.selected?'checked':''} ${row.supported?'':'disabled'}><strong data-i18n-skip>${esc(row.upstream_model)}</strong></label><span class="api-tag" data-state="${esc(row.state)}">${state}</span></div><p class="api-import-price">${esc(price(row))}${row.current_price?' · 已确认':row.rule?' · 本次获取，未确认':''}</p>${row.current_price&&row.rule?`<p class="api-hint">本次获取的新报价（待确认）：${esc(price({...row,current_price:null}))}</p>`:''}<p class="api-hint">${esc(row.note||'仅获取目录，尚未执行模型调用')}</p>${row.rule?.note?`<p class="api-hint">${esc(row.rule.note)}</p>`:''}<details><summary>连接详情${row.state==='changed'?'与变更确认':''}</summary><div class="api-ops-grid"><label>本站模型名称<input data-import-name="${i}" value="${esc(row.name)}" maxlength="120"></label><label>调用方式<select data-import-type="${i}">${protocols.map(([id,name])=>`<option value="${id}" ${row.type===id?'selected':''}>${name}</option>`).join('')}</select></label></div><label>Base URL<input data-import-base="${i}" value="${esc(row.base_url)}" maxlength="500"></label><p class="api-hint">使用 ${row.key_ids.length} 把所选 Key；${esc(row.source)}</p>${row.existing_id?`<p class="api-hint">现有地址：${esc(row.existing_base_url)}。默认保留地址、别名、停用状态及价格，仅补充所选 Key。</p><label class="api-checkbox"><input type="checkbox" data-import-replace="${i}" ${row.replace?'checked':''}>采用本次地址和协议，保留已有别名、Key、价格及启停状态</label>`:''}</details></article>`;
    }).join('')||'<p class="api-empty">没有匹配的模型；可调整搜索或导入配置。</p>';
  }
  function settings(){
    const value=$('api-ops-form').elements.import_base.value;
    let host='';try{host=new URL(value).hostname;}catch{}
    $('api-import-mode').hidden=!/(^|\.)qianwenai\.com$/.test(host);
    $('api-import-group').hidden=!/(^|\.)autodl\.art$/.test(host);
    $('api-ops-form').elements.import_group.required=false;
  }
  function open(){
    station=ui.current();if(!station.keys.length){ui.notice('请先添加 API Key，再获取模型。');return;}
    abort?.abort();version++;rows=[];preview=null;page=1;writeToken=token();
    ui.open('获取模型与批量接入',`<div id="api-station-import"><p class="api-hint">1. 选择 Key 并获取目录　2. 搜索、勾选模型　3. 确认接入。不会发送模型生成请求。</p><div class="api-ops-grid">${ui.field('中转站地址 / Base URL','import_base',station.base_url||station.website||'','url','required maxlength="500" placeholder="粘贴官网或 API 地址"')}${ui.select('接口协议','import_type',protocols,1)}</div><div class="api-ops-grid"><div id="api-import-mode">${ui.select('此 Key 对应的方案','import_mode',[['auto','请选择方案'],['payg','按量计费'],['subscription','Token Plan 套餐']],'auto')}</div><div id="api-import-group">${ui.select('AutoDL 令牌类型','import_group',[['','仅获取目录，价格暂不确认'],['discount','标准令牌（discount）'],['enterprise','企业令牌（enterprise）']],station.quote_account?.billing_group||'')}</div></div><fieldset class="api-station-choices"><legend>使用哪些 API Key</legend>${station.keys.map(key=>`<label class="api-checkbox"><input type="checkbox" name="import_key" value="${esc(key.id)}" ${key.enabled?'checked':''}>${esc(key.name)}${key.enabled?'':'（已停用）'}</label>`).join('')}</fieldset><details class="api-import-paste"><summary>无法自动获取？批量粘贴模型、配置或官网调用示例</summary>${ui.textarea('模型清单 / JSON / CSV / cURL','import_content','','maxlength="300000" spellcheck="false" autocomplete="off" placeholder="可每行填写一个 model name，或粘贴包含模型、地址的配置及 cURL 调用示例"')}<p class="api-hint">可以直接粘贴模型列表；不同地址可从表格复制“模型名称、Base URL、调用方式”三列（含表头）。只解析、不执行命令；示例里的 Key 不会导入。</p></details><div class="api-actions"><button type="button" class="primary" data-import-fetch>获取模型并预览</button><span class="api-hint" id="api-import-progress" role="status"></span></div><div id="api-import-results" hidden><p id="api-import-warnings" class="api-hint"></p><div class="api-import-toolbar"><input type="search" id="api-import-search" aria-label="搜索待接入模型" placeholder="搜索模型…"><button type="button" data-import-select-page>选择本页</button><button type="button" data-import-select-new>选择全部新增</button><button type="button" data-import-clear>清空选择</button></div><p id="api-import-count" role="status"></p><div id="api-import-preview" role="region" aria-label="模型接入预览"></div><div class="api-record-pager"><button type="button" id="api-import-prev" data-import-page="-1">上一页</button><span id="api-import-page"></span><button type="button" id="api-import-next" data-import-page="1">下一页</button></div><div id="api-import-prices">${ui.check('我已核对并采用本次报价（仅用于尚未定价的模型）','import_prices',false)}</div><p class="api-hint">未采用的报价记入“报价与历史”待确认，已有确认价格不改写。目录列出不等于已开通；未知价格不会记为 0 元。新增连接沿用此中转站已有的共享容量规则。</p></div></div>`,async()=>{
      if(!preview||preview.signature!==signature())throw new Error('连接信息已变化，请重新获取并预览。');
      const selected=rows.filter(row=>row.selected);if(!selected.length)throw new Error('请先选择模型。');
      if(selected.some(row=>!row.base_url.trim()))throw new Error('所选模型的 Base URL 不能为空，可重新获取自动地址。');
      const models=selected.map(row=>Object.fromEntries(Object.entries({name:row.name,upstream_model:row.upstream_model,base_url:row.base_url,type:row.type,key_ids:row.key_ids,rule:row.rule,source:row.source,existing_id:row.existing_id,update_existing:!!row.replace}).filter(([,value])=>value!==undefined)));
      const result=await ui.request(`${base}/${station.id}/models/batch`,'POST',{request_id:writeToken,revision:preview.revision,key_ids:keys(),models,accept_prices:ui.checked('import_prices')});
      ui.setFeedback(result.errors?.length?result.errors.join(' '):`已接入：新增 ${result.added} · 更新 ${result.updated} · 保留 ${result.skipped}`);
    });
    settings();$('api-ops-save').disabled=true;$('api-ops-save').textContent='请先获取模型';
  }
  async function fetchModels(button){
    if(!$('api-ops-form').reportValidity())return;
    if(!keys().length){say('请至少选择一把 API Key。');return;}
    abort?.abort();abort=new AbortController();const active=++version,snapshot=signature();
    preview=null;rows=[];$('api-import-results').hidden=true;$('api-ops-form').elements.import_prices.checked=false;
    button.disabled=true;$('api-ops-save').disabled=true;$('api-import-progress').textContent='正在获取模型目录…';say('');
    try{
      const result=await ui.request(`${base}/${station.id}/discover`,'POST',query(),{signal:AbortSignal.any([abort.signal,AbortSignal.timeout(50000)])});
      if(active!==version||!$('api-station-import'))return;
      if(snapshot!==signature()){say('连接信息已变化，请重新获取。');return;}
      preview={...result,signature:snapshot};rows=result.items.map(row=>({...row,selected:false,replace:false}));page=1;
      $('api-import-results').hidden=false;$('api-import-warnings').textContent=(result.warnings||[]).join(' ');
      $('api-import-prices').hidden=!rows.some(row=>row.rule&&row.rule.mode!=='unpriced'&&!row.current_price);
      $('api-import-progress').textContent=`已获取 ${rows.length} 个模型 · 尚未执行模型调用`;render();
    }catch(error){if(active===version&&$('api-station-import')){say(error.name==='TimeoutError'?'获取目录超时，请稍后重试或使用配置导入。':error.name==='AbortError'?'':error.message);$('api-import-progress').textContent='获取未完成，原配置保留';}}
    finally{if(active===version&&button.isConnected)button.disabled=false;}
  }
  function bulkKeys(){
    const current=ui.current(),request_id=token();
    ui.open('批量添加上游 API Key',ui.textarea('API Key（每行一把，最多 50 把）','batch_keys','','required maxlength="205000" spellcheck="false" autocomplete="off" class="api-import-secrets"')+'<p class="api-hint">重复 Key 会跳过；密钥加密保存，不回显。添加后通过“获取模型”选择它们可用于哪些模型。</p>'+ui.check('同时用于此中转站已有的模型（确认这些 Key 均有对应权限时勾选）','batch_existing_models',false),async()=>{
      const values=ui.values().batch_keys.split(/\r?\n/).map(value=>value.trim()).filter(Boolean);
      if(!values.length||values.length>50)throw new Error('请填写 1–50 把 API Key，每行一把。');
      const result=await ui.request(`${base}/${current.id}/keys/batch`,'POST',{request_id,revision:current.revision,keys:values.map((api_key,index)=>({name:`Key ${current.keys.length+index+1}`,api_key})),model_ids:ui.checked('batch_existing_models')?current.models.map(row=>row.id):[]});
      ui.setFeedback(result.errors?.length?result.errors.join(' '):`已添加 ${result.added} 把 Key · 跳过重复 ${result.skipped} 把；下一步点击“获取模型 / 批量接入”。`);
    });
  }
  function change(event){
    if(!$('api-station-import'))return;
    const node=event.target,d=node.dataset;
    if(node.id==='api-import-search'){page=1;render();return;}
    if(d.importSelect!==undefined){
      const row=rows[Number(d.importSelect)];row.selected=node.checked;
      if(rows.filter(row=>row.selected).length>200){row.selected=false;node.checked=false;say('一次最多接入 200 个模型，请分批选择。');}render();
      $('api-import-preview').querySelector(`[data-import-select="${d.importSelect}"]`)?.focus({preventScroll:true});return;
    }
    for(const [key,field] of [['importName','name'],['importBase','base_url'],['importType','type'],['importReplace','replace']])if(d[key]!==undefined){
      const row=rows[Number(d[key])];row[field]=field==='replace'?node.checked:field==='type'?Number(node.value):node.value;
      if(field==='base_url'||field==='type'){row.rule=null;row.note='已调整连接，请重新核对计价。';}return;
    }
    if(['import_base','import_type','import_mode','import_group','import_content','import_key'].includes(node.name)){
      settings();$('api-ops-save').disabled=true;$('api-ops-save').textContent='请重新获取模型';
      if(preview)say('连接信息已变化，请重新获取并预览。');
    }
  }
  async function click(event){
    const button=event.target.closest('button');if(!button)return;const d=button.dataset;
    if(d.stationImport!==undefined){open();return;}
    if(d.stationBulkKeys!==undefined){bulkKeys();return;}
    if(d.importFetch!==undefined){await fetchModels(button);return;}
    if(!$('api-station-import'))return;
    if(d.importPage){page+=Number(d.importPage);render();}
    if(d.importClear!==undefined){rows.forEach(row=>row.selected=false);render();}
    if(d.importSelectPage!==undefined||d.importSelectNew!==undefined){
      const target=d.importSelectNew!==undefined?matches().filter(row=>row.state==='new'):matches().slice((page-1)*30,page*30);
      if(new Set([...rows.filter(row=>row.selected),...target.filter(row=>row.supported)]).size>200){say('一次最多接入 200 个模型，请先搜索或选择本页。');return;}
      target.filter(row=>row.supported).forEach(row=>row.selected=true);render();
    }
  }
  return {init(toolkit){ui=toolkit;$('view-api2api').addEventListener('click',click);$('view-api2api').addEventListener('input',change);$('view-api2api').addEventListener('change',event=>{if(event.target.type==='checkbox'||event.target.tagName==='SELECT')change(event);});
    $('api-ops-dialog').addEventListener('close',()=>{version++;abort?.abort();preview=null;rows=[];});}};
})();
