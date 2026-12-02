/* Supplier costs are separate from the gateway's legacy quota counters. */
window.ApiOperationsView=(()=>{
  const $=id=>document.getElementById(id),base='/api/admin/api2api/operations';
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num=value=>Number(value||0).toLocaleString('zh-CN');
  const yuan=value=>value===null||value===undefined?'待核对':'¥'+Number(value).toLocaleString('zh-CN',{maximumFractionDigits:9});
  const stamp=value=>value?new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}):'尚未同步';
  let admin=false,data=null,personal=null,users=[],priceAccount=null,priceData=null,pricePage=1,costUser=null;
  let saving=false,dirty=false,submitAction=null,sequence=0,leaveDecision=null,opener=null;
  const dialog=$('api-ops-dialog');
  async function request(url,method='GET',payload){
    const response=await fetch(url,{method,cache:'no-store',...(payload===undefined?{}:{headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})});
    let result;try{result=await response.json();}catch{throw new Error('服务暂未返回可读取的信息，请稍后重试');}
    if(!response.ok)throw new Error(typeof result.detail==='string'?result.detail:result.error?.message||`HTTP ${response.status}`);return result;
  }
  function notice(text){$('api-ops-feedback').textContent=text;}
  function close(){
    if(saving){$('api-ops-status').textContent='正在保存，请稍候。';return;}
    if(dirty){$('api-ops-discard').hidden=false;$('api-ops-keep').focus();return;}
    dialog.close();
  }
  function open(title,body,save=null){
    if(saving)return;
    if(!dialog.open)opener=document.activeElement;
    sequence++;dirty=false;submitAction=save;$('api-ops-title').textContent=title;
    $('api-ops-body').innerHTML=body;$('api-ops-save').hidden=!save;$('api-ops-save').textContent='保存';
    $('api-ops-status').textContent='';$('api-ops-discard').hidden=true;$('api-ops-cancel').textContent=save?'取消':'关闭';
    if(!dialog.open)dialog.showModal();
    ($('api-ops-body').querySelector('input:not([type="checkbox"]),select,textarea')||$('api-ops-close')).focus({preventScroll:true});
  }
  const field=(label,name,value='',type='text',extra='')=>`<label for="api-ops-field-${name}">${esc(label)}<input id="api-ops-field-${name}" name="${name}" type="${type}" value="${esc(value)}" ${extra} /></label>`;
  const textarea=(label,name,value,extra='')=>`<label for="api-ops-field-${name}">${esc(label)}<textarea id="api-ops-field-${name}" name="${name}" ${extra}>${esc(value)}</textarea></label>`;
  const select=(label,name,rows,value)=>`<label for="api-ops-field-${name}">${esc(label)}<select id="api-ops-field-${name}" name="${name}" required>${rows.map(([id,label])=>`<option value="${esc(id)}" ${String(id)===String(value)?'selected':''}>${esc(label)}</option>`).join('')}</select></label>`;
  const check=(label,name,checked)=>`<label class="api-checkbox"><input name="${name}" type="checkbox" ${checked?'checked':''} />${esc(label)}</label>`;
  const values=()=>Object.fromEntries(new FormData($('api-ops-form')).entries());
  const checked=name=>$('api-ops-form').elements.namedItem(name)?.checked===true;
  function pageButtons(page,total,kind){const pages=Math.max(1,Math.ceil(total/20));return `<div class="api-record-pager"><span>${num(total)} 条 · ${page} / ${pages}</span><div class="api-actions"><button type="button" data-ops-page="${kind}" data-page="${page-1}" ${page<=1?'disabled':''}>上一页</button><button type="button" data-ops-page="${kind}" data-page="${page+1}" ${page>=pages?'disabled':''}>下一页</button></div></div>`;}
  function internalMode(enabled){
    $('api-limits-unlimited').closest('section').hidden=enabled;
    $('api-limits-query-quota').closest('label').hidden=enabled;
    $('api-config-quota').closest('.api-form-fields').hidden=enabled;
    $('admin-api-usage-rows').closest('article').hidden=enabled;
    $('api-model-recharge').parentElement.hidden=enabled;
    $('api-key-usage-heading').textContent=enabled?'已用 Token':'已用额度';
    $('api-key-usage-heading').title=enabled?'内部计量启用后的累计 Token':'';
    if(enabled){
      const metric=$('api-metric-quota');metric.previousElementSibling.textContent='本月计价费用';
      metric.textContent=yuan(personal?.summary.monthly.amount);
      $('api-quota-hint').textContent='服务商计价 · 未折算充值优惠';
      $('api-limits-dialog').querySelector('.api-key-editor-heading p').textContent='设置名称、有效期、模型及 IP 限制；使用上限由管理员按账户设置。';
    }
  }
  async function refreshPersonal(){
    const result=await request('/api/api2api/costs');personal=result;
    $('api-ops-personal').hidden=!result.settings.enabled;
    internalMode(result.settings.enabled);
    if(!result.settings.enabled)return;
    const s=result.summary,l=s.limits;
    $('api-ops-summary').innerHTML=`<div><span class="api-hint">本月 Token</span><strong>${num(s.monthly.tokens)}</strong><small class="api-hint">上限 ${l.token_limit===null?'不限':num(l.token_limit)}</small></div><div><span class="api-hint">本月服务商计价</span><strong>${yuan(s.monthly.amount)}</strong><small class="api-hint">上限 ${l.amount_limit===null?'不限':yuan(l.amount_limit)}</small></div><div><span class="api-hint">待核对记录</span><strong>${num(s.monthly.unpriced)}</strong><small class="api-hint">${s.month} · 北京时间月度周期 · 进行中 ${s.active} · 结算待核 ${s.pending}</small></div>`;
    $('api-ops-lifetime').textContent=`内部计量累计 ${num(s.lifetime.tokens)} Token · 已计价 ${yuan(s.lifetime.amount)}；待核对 ${num(s.lifetime.unpriced)} 条。删除密钥不影响统计；启用前的历史用量保留在总览，费用不按新价格回填。`;
  }
  function render(){
    if(!data)return;
    const suppliers=new Map(data.suppliers.map(row=>[row.id,row]));
    const accountQuery=$('api-ops-account-search').value.trim().toLowerCase();
    const accounts=data.accounts.filter(row=>[row.name,row.billing_group,suppliers.get(row.supplier_id)?.name].join(' ').toLowerCase().includes(accountQuery));
    $('api-ops-account-count').textContent=`${accounts.length} / ${data.accounts.length} 个采购账号`;
    $('api-ops-metering').textContent=data.metering.enabled?'暂停内部计量':'启用内部计量';
    $('api-ops-mode').textContent=data.metering.enabled?'已启用 · 不使用钱包余额':'尚未启用 · 配置报价后可启用';
    $('api-ops-suppliers').innerHTML=data.suppliers.map(row=>`<button type="button" class="api-tag" data-ops-supplier="${row.id}" title="${esc("编辑服务商 "+row.name)}" aria-label="${esc("编辑服务商 "+row.name)}"><span>${esc(row.name)}${row.enabled?'':' · 报价停用'}</span><svg aria-hidden="true" viewBox="0 0 24 24"><use href="/static/test-api-icons.svg#edit"></use></svg></button>`).join(' ')||'<p class="api-hint">先添加服务商，再登记采购账号和渠道归属。</p>';
    $('api-ops-accounts').innerHTML=accounts.map(row=>`<article class="api-ops-item"><header><strong>${esc(row.name)} <small class="api-hint">${esc(suppliers.get(row.supplier_id)?.name)} · ${esc(row.billing_group||'标准档位')}</small></strong><div class="api-actions"><button type="button" data-ops-account="${row.id}">编辑</button><button type="button" data-ops-sync="${row.id}" ${['autodl','qianwen'].includes(suppliers.get(row.supplier_id)?.kind)?'':'disabled title="此来源暂无可用的公开报价接口，请导入或手动确认"'}>同步报价</button><button type="button" data-ops-prices="${row.id}">查看报价</button></div></header><p>同步：${esc(stamp(row.last_sync))} · ${row.sync_enabled?'每小时自动同步':['autodl','qianwen'].includes(suppliers.get(row.supplier_id)?.kind)?'手动同步':'通过导入或手动确认报价'}</p>${row.sync_error?`<p class="api-bad">${esc(row.sync_error)}</p>`:''}</article>`).join('')||`<p class="api-hint">${accountQuery?'没有匹配的采购账号。':'暂无采购账号。账号别名用于区分实际共享账单与容量；这里不填写登录密码。'}</p>`;
    renderChannels();
    const query=$('api-ops-user-search').value.toLowerCase();
    $('api-ops-users').innerHTML=users.filter(row=>`${row.username} ${row.note}`.toLowerCase().includes(query)).map(row=>{
      const s=row.usage,l=s.limits,paused=data.metering.enabled&&((l.token_limit!==null&&s.monthly.tokens>=l.token_limit)||(l.amount_limit!==null&&Number(s.monthly.amount)>=Number(l.amount_limit)));
      const meter=(value,maximum,label)=>maximum===null?'':`<meter class="api-ops-limit-meter" min="0" max="${Math.max(1,Number(maximum))}" value="${Math.min(Number(value),Math.max(1,Number(maximum)))}" aria-label="${esc(row.username+' '+label+'使用情况')}" title="${esc(num(Number(value))+' / '+num(Number(maximum)))}"></meter>`;
      return `<tr><td><span class="api-ops-user-name" title="${esc(row.username)}">${esc(row.username)}</span><small class="api-ops-user-note" title="${esc(row.note)}">${esc(row.note)}</small><span class="api-ops-user-state ${paused?'api-bad':'api-dim'}">${paused?'已暂停新调用':data.metering.enabled?'按上限核验':'计量未启用'}</span></td><td>${num(s.monthly.tokens)}${meter(s.monthly.tokens,l.token_limit,'Token')}</td><td>${yuan(s.monthly.amount)}${meter(s.monthly.amount,l.amount_limit,'人民币')}${s.monthly.unpriced?`<small>${s.monthly.unpriced} 条费用待核对</small>`:''}</td><td>${l.token_limit===null?'不限':num(l.token_limit)} Token<br>${l.amount_limit===null?'不限':yuan(l.amount_limit)}</td><td><div class="api-actions"><button type="button" class="api-link" data-ops-limits="${esc(row.id)}">使用上限</button><button type="button" class="api-link" data-ops-user-costs="${esc(row.id)}">计价记录</button></div></td></tr>`;
    }).join('')||'<tr><td colspan="5" class="api-empty">没有符合条件的用户</td></tr>';
  }
  function renderChannels(){
    if(!data)return;
    $('api-channels').innerHTML=data.channels.map(row=>{const binding=data.bindings.find(item=>item.channel_id===row.id),account=data.accounts.find(item=>item.id===binding?.account_id);return `<article class="api-ops-item"><header><strong>${esc(row.name)}</strong><span class="${row.status===1?'api-good':'api-dim'}">${row.status===1?'启用':'停用'}</span></header><p>${esc(row.base_url)}</p><p>${esc(row.models)}</p><p>采购账号：${esc(account?.name||'尚未绑定')} · 优先级 ${row.priority||0} · 权重 ${row.weight||0}</p><div class="api-actions"><button type="button" data-ops-binding="${row.id}">绑定账号</button>${[1,14,24].includes(row.type)?`<button type="button" data-ops-channel="${row.id}">编辑</button>`:'<span class="api-hint">特殊适配渠道保留原配置</span>'}<button type="button" data-ops-toggle="${row.id}">${row.status===1?'停用':'启用'}</button></div></article>`;}).join('')||'<p class="api-empty">暂无渠道，请添加上游连接。</p>';
  }
  async function refreshAdmin(){
    if(!admin)return;
    [data,{items:users}]=await Promise.all([request(base),request(base+'/users')]);
    render();
  }
  async function refresh(){
    await Promise.all([refreshPersonal(),admin?refreshAdmin():null]);
  }
  function supplierEditor(id){
    const row=data.suppliers.find(row=>row.id===id),presets=data.presets;
    open(row?'编辑服务商':'添加服务商',field('名称','name',row?.name||presets.qiqi.name, 'text','required maxlength="80"')+select('平台类型','kind',Object.entries(presets).map(([id,p])=>[id,p.name]),row?.kind||'qiqi')+field('官网（HTTPS）','website',row?.website??presets.qiqi.website,'url')+check('启用报价来源（不改变渠道开关）','enabled',row?row.enabled:true),async()=>{
      const v=values();await request(base+'/suppliers'+(row?'/'+row.id:''),row?'PUT':'POST',{...v,enabled:checked('enabled'),...(row?{revision:row.revision}:{})});
    });
    $('api-ops-form').elements.kind.addEventListener('change',event=>{if(!row){const p=presets[event.target.value];$('api-ops-form').elements.name.value=p.name;$('api-ops-form').elements.website.value=p.website;}});
  }
  function accountEditor(id){
    const row=data.accounts.find(row=>row.id===id);
    if(!data.suppliers.length){notice('请先添加服务商');return;}
    open(row?'编辑采购账号':'添加采购账号',select('服务商','supplier_id',data.suppliers.map(row=>[row.id,row.name]),row?.supplier_id)+field('账号别名','name',row?.name||'','text','required maxlength="80"')+field('实际计费档位','billing_group',row?.billing_group||'','text','placeholder="AutoDL 填 discount 或 enterprise；其他平台按实际档位登记"')+check('每小时同步公开报价','sync_enabled',row?.sync_enabled)+`<p class="api-hint">此处登记采购来源，不保存服务商登录密码。自动同步只跟踪已由管理员确认的模型和价格来源。</p>`,async()=>{
      const v=values();await request(base+'/accounts'+(row?'/'+row.id:''),row?'PUT':'POST',{...v,sync_enabled:checked('sync_enabled'),...(row?{revision:row.revision}:{})});
    });
    if(row)$('api-ops-form').elements.supplier_id.disabled=true;
    const updateSync=()=>{
      const form=$('api-ops-form'),supplier=data.suppliers.find(s=>s.id===form.elements.supplier_id.value);
      form.elements.sync_enabled.disabled=!['autodl','qianwen'].includes(supplier?.kind);
      if(form.elements.sync_enabled.disabled)form.elements.sync_enabled.checked=false;
    };
    $('api-ops-form').elements.supplier_id.addEventListener('change',updateSync);updateSync();
    if(row){const original=submitAction;submitAction=async()=>{ $('api-ops-form').elements.supplier_id.disabled=false;try{await original();}finally{$('api-ops-form').elements.supplier_id.disabled=true;} };}
  }
  function bindingEditor(identifier){
    if(!data.accounts.length){notice('请先登记采购账号');return;}
    const row=data.bindings.find(row=>row.channel_id===identifier);
    open('绑定采购账号',select('采购账号','account_id',data.accounts.map(row=>[row.id,row.name]),row?.account_id)+`<p class="api-hint">一把上游 Key 对应一个渠道；共享容量请在“并发与排队”中归入同一容量池。</p>`,async()=>{await request(base+`/channels/${identifier}/binding`,'PUT',{account_id:values().account_id,revision:row?.revision||0});});
  }
  function channelEditor(identifier){
    const row=data.channels.find(row=>row.id===identifier);
    open('编辑上游渠道',field('渠道名称','name',row.name,'text','required')+field('上游 Base URL','base_url',row.base_url,'url','required')+select('协议适配','type',[[1,'OpenAI 兼容'],[14,'Anthropic'],[24,'Gemini']],row.type)+field('替换上游 Key（留空保留）','api_key','','password','autocomplete="new-password"')+textarea('可调用模型（英文逗号分隔）','models',row.models,'required')+textarea('模型映射 JSON','model_mapping',row.model_mapping||'{}','required')+`<div class="api-ops-grid">${field('优先级','priority',row.priority||0,'number','min="0" max="10000" required')}${field('权重','weight',row.weight||0,'number','min="0" max="10000" required')}</div>`,async()=>{const v=values();await request(base+`/channels/${identifier}`,'PUT',{...v,type:Number(v.type),priority:Number(v.priority),weight:Number(v.weight),models:v.models.split(',').map(v=>v.trim()).filter(Boolean),model_mapping:JSON.parse(v.model_mapping),revision:row.revision});});
  }
  function limitsEditor(identifier){
    const row=users.find(row=>row.id===identifier),limit=row.usage.limits;
    open('账户月度使用上限 · '+row.username,`<p class="api-hint">同一账户全部 Key 合并。北京时间每月 1 日 00:00 开始新周期；任一上限达到后暂停新请求，已开始的调用继续完成。留空表示不限，0 表示不允许新调用。</p><div class="api-ops-grid">${field('Token 上限','token_limit',limit.token_limit??'','number','min="0" max="9007199254740991" step="1"')}${field('人民币上限（元）','amount_limit',limit.amount_limit??'','number','min="0" max="1000000000" step="any"')}</div><p class="api-hint">设置人民币上限后，没有已确认价格的模型不可调用。此处设置使用上限，不涉及充值或余额。</p>`,async()=>{const v=values();await request(base+`/users/${encodeURIComponent(identifier)}/limits`,'PUT',{token_limit:v.token_limit===''?null:Number(v.token_limit),amount_limit:v.amount_limit===''?null:v.amount_limit,revision:limit.revision});});
  }
  async function prices(identifier,preserve=false){
    const previous=preserve?{query:$('api-ops-price-search').value,state:$('api-ops-price-state').value,page:pricePage}:null;
    const version=++sequence;notice('正在读取报价…');
    const result=await request(base+`/accounts/${identifier}/prices`);if(version!==sequence)return;
    priceAccount=identifier;priceData=result;pricePage=previous?.page||1;
    open('模型报价 · '+data.accounts.find(row=>row.id===identifier).name,`<div class="api-ops-toolbar"><input id="api-ops-price-search" type="search" placeholder="搜索模型 ID…" aria-label="搜索采购报价" /><select id="api-ops-price-state" aria-label="报价版本状态"><option value="all">全部版本</option><option value="current">当前生效</option><option value="pending">待确认</option><option value="history">历史版本</option></select><button type="button" data-ops-manual="">手动确认报价</button><button type="button" data-ops-import="">导入报价 JSON</button></div><p class="api-hint">公开报价须先核对账号计费档位再确认；未知规则保留原文，不记作零费用。</p><div id="api-ops-price-list"></div><div id="api-ops-price-pager"></div>`);
    $('api-ops-price-search').value=previous?.query||'';$('api-ops-price-state').value=previous?.state||'all';
    $('api-ops-price-search').addEventListener('input',()=>{pricePage=1;renderPrices();});
    $('api-ops-price-state').addEventListener('change',()=>{pricePage=1;renderPrices();});renderPrices();notice('');
  }
  function rateDescription(rule){
    if(rule.mode==='subscription')return '套餐来源 · 逐次费用待核对';
    if(rule.mode==='unpriced')return '价格待确认';
    if(rule.mode==='request')return yuan(rule.request_price)+' / 次';
    if(rule.mode==='scheduled')return '分时动态价格 · 北京时间';
    return rule.tiers.map((tier,index)=>`${inputRange(rule.tiers,index)}：输入 ${yuan(tier.rates.input)} / 输出 ${yuan(tier.rates.output)} 每百万 Token${tier.rates.cache_read!==undefined?' · 缓存读取 '+yuan(tier.rates.cache_read):''}${tier.rates.cache_write_5m!==undefined?' · 缓存写入5m '+yuan(tier.rates.cache_write_5m):''}${tier.rates.cache_write_1h!==undefined?' · 缓存写入1h '+yuan(tier.rates.cache_write_1h):''}`).join('；');
  }
  function inputRange(tiers,index){
    const maximum=tiers[index].max_input_tokens,previous=index?tiers[index-1].max_input_tokens:null;
    return maximum===null?(index?'输入 > '+num(previous):'全部输入'):(index?num(previous)+' < 输入 ≤ '+num(maximum):'输入 ≤ '+num(maximum));
  }
  function ruleTable(rule){
    if(rule.mode==='scheduled'){
      const clock=value=>String(Math.floor(value/60)).padStart(2,'0')+':'+String(value%60).padStart(2,'0');
      const days=['周一','周二','周三','周四','周五','周六','周日'];
      return `<p class="api-hint">北京时间，按请求开始时刻匹配时段。</p>`+rule.periods.map(period=>`<section class="api-ops-schedule"><h5>${esc(period.weekdays.length===7?'每天':period.weekdays.map(day=>days[day-1]).join('、'))} ${clock(period.start_minute)}–${clock(period.end_minute)}</h5>${ruleTable(period.rule)}</section>`).join('')+`<section class="api-ops-schedule"><h5>其余时段</h5>${ruleTable(rule.default)}</section>`;
    }
    if(rule.mode!=='token')return `<p class="api-hint">${esc(rateDescription(rule))}</p>`;
    const fields=Object.entries({input:'输入',output:'输出',cache_read:'缓存读取',cache_write_5m:'缓存写入 5m',cache_write_1h:'缓存写入 1h'}).filter(([name])=>['input','output','cache_read'].includes(name)||rule.tiers.some(tier=>tier.rates[name]!==undefined));
    return `<p class="api-hint">人民币／百万 Token；输入含缓存，按整笔请求选择一档。</p><div class="api-table-wrap"><table aria-label="服务商分档价格"><thead><tr><th>输入长度</th>${fields.map(([,label])=>`<th>${label}</th>`).join('')}</tr></thead><tbody>${rule.tiers.map((tier,index)=>`<tr><th>${esc(inputRange(rule.tiers,index))}</th>${fields.map(([name])=>`<td>${tier.rates[name]===undefined?'待确认':yuan(tier.rates[name])}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  }
  function modelPrices(offers){
    if(!offers?.length)return '<p class="api-hint">实际采购价格尚未确认，费用将标为待核对。</p>';
    const grouped=new Map();for(const row of offers){const previous=grouped.get(row.price_id);if(previous)previous.channels++;else grouped.set(row.price_id,{...row,channels:1});}
    return `<div class="api-ops-list">`+[...grouped.values()].map(row=>`<article class="api-ops-item"><header><strong>${esc(row.supplier)}</strong><span class="api-ops-price-state">${row.rule.mode==='subscription'?'已登记套餐':row.rule.mode==='unpriced'?'价格待确认':'已确认报价'}</span></header><p>上游模型：${esc(row.model)} · 适用 ${row.channels} 条渠道</p>${ruleTable(row.rule)}<p class="api-ops-price-source">${esc(row.source)} · 价格版本 ${esc(row.price_id)}</p><details><summary>完整计价规则</summary><pre>${esc(JSON.stringify(row.rule,null,2))}</pre></details></article>`).join('')+'</div>';
  }
  function renderPrices(){
    const query=$('api-ops-price-search').value.toLowerCase(),state=$('api-ops-price-state').value;
    const rows=priceData.items.filter(row=>row.model.toLowerCase().includes(query)&&(state==='all'||state==='current'&&row.current||state==='pending'&&!row.approved||state==='history'&&row.approved&&!row.current));
    pricePage=Math.min(pricePage,Math.max(1,Math.ceil(rows.length/20)));
    $('api-ops-price-list').innerHTML=rows.slice((pricePage-1)*20,pricePage*20).map(row=>{const raw=priceData.quotes.find(q=>q.model===row.model);return `<article class="api-ops-item"><header><strong>${esc(row.model)}</strong><span class="api-ops-price-state">${row.current?'当前生效':row.approved?'历史已确认':'待确认'}</span></header><p>${esc(rateDescription(row.rule))}</p><p>${esc(row.source)} · ${esc(stamp(row.observed_at))}</p><details><summary>计价规则与原始报价</summary><pre>${esc(JSON.stringify(row.rule,null,2))}</pre>${raw?`<pre>${esc(JSON.stringify(raw.raw,null,2))}</pre>`:''}</details><div class="api-actions">${!['unpriced','subscription'].includes(row.rule.mode)?`<button type="button" data-ops-confirm="${row.id}">${row.current?'确认并自动跟踪':'确认此报价并自动跟踪'}</button>`:''}<button type="button" data-ops-manual="${row.id}">手动修订</button></div></article>`;}).join('')||'<p class="api-empty">暂无匹配报价，可同步公开报价、导入或手动确认。</p>';
    $('api-ops-price-pager').innerHTML=pageButtons(pricePage,rows.length,'prices');
  }
  function manualPrice(identifier){
    const row=priceData.items.find(row=>row.id===identifier),rule=row?.rule||{mode:'token',tiers:[{max_input_tokens:null,rates:{input:'',output:''}}]};
    const rates=rule.tiers?.[0]?.rates||{},advanced=rule.mode==='scheduled'||(rule.tiers?.length||0)>1;
    const rateFields=Object.entries({input:'输入',output:'输出',cache_read:'缓存读取',cache_write_5m:'缓存写入（5分钟）',cache_write_1h:'缓存写入（1小时）'}).map(([key,label])=>field(label+'（元／百万 Token）',key,rates[key]??'','number','min="0" step="any"')).join('');
    open('手动确认模型报价',field('上游模型 ID','model',row?.model||'','text','required maxlength="120"')+field('计价依据／官方价格链接','source',row?.source?.replace(/^手动确认 · /,'')||'','text','required maxlength="1800"')+select('计价方式','mode',[['token','按 Token'],['request','按请求次数'],['subscription','Coding Plan 套餐'],['unpriced','暂未确认']],advanced?'token':rule.mode)+`<div id="api-ops-token-rates" class="api-ops-grid">${rateFields}</div><div id="api-ops-request-rate">${field('每次请求（元）','request_price',rule.request_price??'','number','min="0" step="any"')}</div>`+check('使用已核对的分档／分时规则','advanced',advanced)+`<details ${advanced?'open':''}><summary>高级计价规则</summary>${textarea('规则 JSON','rule',JSON.stringify(rule,null,2))}</details><p class="api-hint">缓存单价未知时留空；0 仅用于服务商明确免费的项目。保存创建新价格版本并停止自动跟踪，旧记录不变。</p>`,async()=>{
      const v=values();let price;
      if(checked('advanced'))price=JSON.parse(v.rule);
      else if(v.mode==='token'){
        if(v.input===''||v.output==='')throw new Error('请填写输入与输出单价');
        price={mode:'token',tiers:[{max_input_tokens:null,rates:Object.fromEntries(['input','output','cache_read','cache_write_5m','cache_write_1h'].filter(key=>v[key]!=='').map(key=>[key,v[key]]))}]};
      }else if(v.mode==='request'){
        if(v.request_price==='')throw new Error('请填写每次请求的价格');price={mode:'request',request_price:v.request_price};
      }else price={mode:v.mode};
      await request(base+`/accounts/${priceAccount}/prices`,'POST',{model:v.model,source:v.source,rule:price});
    });
    const update=()=>{$('api-ops-token-rates').hidden=checked('advanced')||values().mode!=='token';$('api-ops-request-rate').hidden=checked('advanced')||values().mode!=='request';};
    $('api-ops-form').elements.mode.addEventListener('change',update);$('api-ops-form').elements.advanced.addEventListener('change',update);update();
  }
  function importPrices(){
    open('导入官方导出报价',textarea('标准报价 JSON（最多 64 KB）','json',JSON.stringify({source:'官方导出文件或价格链接',items:[{model:'model-id',rule:{mode:'token',tiers:[{max_input_tokens:null,rates:{input:'1',output:'2'}}]}}]},null,2),'required'),async()=>{const raw=values().json;if(new TextEncoder().encode(raw).length>64000)throw new Error('请拆分为小于 64 KB 的报价文件');await request(base+`/accounts/${priceAccount}/import`,'POST',JSON.parse(raw));});
  }
  async function costs(user=null,page=1){
    const version=++sequence;const result=await request(user?base+`/users/${encodeURIComponent(user)}/costs?page=${page}&page_size=20`:`/api/api2api/costs?page=${page}&page_size=20`);if(version!==sequence)return;
    costUser=user;const rows=result.records;
    open('服务商计价记录',`<p class="api-hint">不保存对话正文。缺少用量或价格时保留“待核对”，不会按零费用统计。</p><div class="api-table-wrap"><table><thead><tr><th>时间（北京）</th><th>模型／服务商</th><th>Token</th><th>人民币</th><th>依据</th></tr></thead><tbody>${rows.items.map(row=>`<tr><td>${esc(stamp(row.occurred_at))}</td><td>${esc(row.model)}<small>${esc(row.supplier)}</small></td><td>${row.total_tokens===null?'待核对':num(row.total_tokens)}</td><td>${yuan(row.amount)}</td><td><details><summary>来源与快照</summary><pre>${esc(JSON.stringify(row,null,2))}</pre></details>${admin&&user?`<button type="button" class="api-link" data-ops-reconcile="${row.log_id}" data-origin="${esc(row.origin)}">登记核对结果</button>`:''}</td></tr>`).join('')||'<tr><td colspan="5" class="api-empty">暂无计价记录</td></tr>'}</tbody></table></div>${pageButtons(page,rows.total,'costs')}`);
  }
  async function handle(event){
    const button=event.target.closest('button');if(!button)return;const d=button.dataset;
    try{
      if(d.opsSupplier!==undefined)supplierEditor(d.opsSupplier);
      if(d.opsAccount!==undefined)accountEditor(d.opsAccount);
      if(d.opsBinding)bindingEditor(Number(d.opsBinding));
      if(d.opsChannel)channelEditor(Number(d.opsChannel));
      if(d.opsLimits)limitsEditor(d.opsLimits);
      if(d.opsUserCosts)await costs(d.opsUserCosts);
      if(d.opsPrices){button.disabled=true;button.textContent='读取中…';await prices(d.opsPrices);}
      if(d.opsManual!==undefined)manualPrice(d.opsManual);
      if(d.opsImport!==undefined)importPrices();
      if(d.opsSync){button.disabled=true;await request(base+`/accounts/${d.opsSync}/sync`,'POST',{});notice('同步完成；新价格须核对确认。');await refreshAdmin();}
      if(d.opsToggle){const row=data.channels.find(row=>row.id===Number(d.opsToggle));button.disabled=true;await request(base+`/channels/${row.id}/enabled`,'PUT',{enabled:row.status!==1,revision:row.revision});await refreshAdmin();}
      if(d.opsConfirm){button.disabled=true;await request(base+`/prices/${d.opsConfirm}/confirm`,'POST',{track:true});await prices(priceAccount,true);}
      if(d.opsReconcile){const id=d.opsReconcile,origin=d.origin;open('登记费用核对结果',field('服务商计价（元）','amount','','number','required min="0" step="any"')+field('总 Token（未知则留空）','total_tokens','','number','min="0" step="1"')+textarea('核对依据','note','','required maxlength="500"'),async()=>{const v=values();await request(base+`/costs/${id}/reconcile`,'POST',{origin,amount:v.amount,total_tokens:v.total_tokens===''?null:Number(v.total_tokens),note:v.note});});}
      if(d.opsPage==='prices'){pricePage=Number(d.page);renderPrices();}
      if(d.opsPage==='costs')await costs(costUser,Number(d.page));
    }catch(error){if(dialog.open)$('api-ops-status').textContent=error.message;else notice(error.message);}
    finally{if(button.isConnected){button.disabled=false;if(d.opsPrices)button.textContent='查看报价';}}
  }
  $('api-ops-form').addEventListener('submit',async event=>{
    event.preventDefault();if(!submitAction||saving)return;saving=true;$('api-ops-save').disabled=true;
    const label=$('api-ops-save').textContent;$('api-ops-save').textContent='保存中…';$('api-ops-form').setAttribute('aria-busy','true');
    $('api-ops-body').inert=true;
    try{
      await submitAction();dirty=false;dialog.close();notice('已保存');
      try{await refresh();}catch{notice('已保存，但页面刷新未完成，请点击刷新。');}
    }
    catch(error){$('api-ops-status').textContent=error instanceof SyntaxError?'JSON 格式无效，请检查引号、逗号和括号。':error.message;}
    finally{saving=false;$('api-ops-body').inert=false;$('api-ops-save').disabled=false;$('api-ops-save').textContent=label;$('api-ops-form').removeAttribute('aria-busy');}
  });
  $('api-ops-form').addEventListener('input',()=>{if(submitAction)dirty=true;});
  $('api-ops-form').addEventListener('change',()=>{if(submitAction)dirty=true;});
  $('api-ops-close').addEventListener('click',close);$('api-ops-cancel').addEventListener('click',close);
  function resolveLeave(value){const decision=leaveDecision;leaveDecision=null;$('api-ops-discard').hidden=true;decision?.resolve(value);}
  function canLeave(){
    if(!dialog.open)return true;if(saving)return false;
    if(!dirty){dialog.close();return true;}
    close();if(!leaveDecision){let resolve;const promise=new Promise(done=>{resolve=done;});leaveDecision={promise,resolve};}
    return leaveDecision.promise;
  }
  dialog.addEventListener('cancel',event=>{event.preventDefault();if(!$('api-ops-discard').hidden)resolveLeave(false);else close();});
  dialog.addEventListener('close',()=>{resolveLeave(!dirty);sequence++;dirty=false;submitAction=null;$('api-ops-body').innerHTML='';(opener?.isConnected&&!opener.disabled?opener:$('api-ops-refresh')).focus({preventScroll:true});});
  $('api-ops-discard-confirm').addEventListener('click',()=>{dirty=false;resolveLeave(true);dialog.close();});
  $('api-ops-keep').addEventListener('click',()=>{resolveLeave(false);$('api-ops-body').querySelector('input,select,textarea')?.focus({preventScroll:true});});
  window.addEventListener('beforeunload',event=>{if(dirty||saving){event.preventDefault();event.returnValue='';}});
  $('view-api2api').addEventListener('click',handle);
  $('api-ops-refresh').addEventListener('click',()=>refresh().catch(error=>notice(error.message)));
  $('api-ops-user-search').addEventListener('input',render);
  $('api-ops-account-search').addEventListener('input',render);
  $('api-ops-my-costs').addEventListener('click',()=>costs().catch(error=>notice(error.message)));
  $('api-ops-metering').addEventListener('click',()=>{
    const enabled=!data.metering.enabled;
    open(enabled?'启用内部计量':'暂停内部计量',`<p>${enabled?'本站按服务商价格记录费用，不使用用户钱包；支持对话、Responses 和 Embeddings，流式调用结束后后台核对网关用量。':'暂停后，新的请求恢复网关原有计量方式。已有费用记录保留，账户人民币／Token 上限暂停执行。'}</p><p class="api-hint">当前限额依据已入账用量；已开始及等待结算的调用可能使最终用量超过上限。</p>`,async()=>{await request(base+'/metering','PUT',{enabled,revision:data.metering.revision});});
  });
  return {start(isAdmin){admin=isAdmin;$('api-ops-admin').hidden=!admin;$('api-ops-users-card').hidden=!admin;},refresh,refreshPersonal,refreshAdmin,renderChannels,modelPrices,internalMode,canLeave,
    activate(name){if(name==='settings'&&admin)refreshAdmin().catch(error=>notice(error.message));},get enabled(){return personal?.settings.enabled===true;}};
})();
