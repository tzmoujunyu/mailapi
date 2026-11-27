(() => {
  const $=id=>document.getElementById(id),card=$('api-admission-card');if(!card)return;
  const t=value=>window.SiteLanguage?.t(value)||value;
  const dialog=$('api-admission-dialog'),form=$('api-admission-form');
  let admin=false,active=false,state=null,channels=[],loading=false,saving=false,sequence=0,abort=null,timer=null,initial='';
  const visible=()=>admin&&active&&location.hash==='#view-api2api'&&!document.hidden;
  const node=(tag,text)=>{const el=document.createElement(tag);if(text!==undefined)el.textContent=text;return el;};
  async function request(url,options={}){
    const response=await fetch(url,{cache:'no-store',...options}),data=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(data.detail||`HTTP ${response.status}`);return data;
  }
  function render(){
    if(!state)return;
    $('api-admission-state').hidden=false;$('api-admission-edit').disabled=false;
    for(const [name,value] of [['active',state.active],['waiting',state.waiting],['default',state.config.user_limit],['timeouts',state.counters.timeouts]])$('api-admission-'+name).textContent=Number(value||0).toLocaleString();
    if(state.config.user_limit===0)$('api-admission-default').textContent=t('不限制');
    $('api-admission-summary').textContent=t(state.config.enabled?'已启用并发控制':'并发控制尚未启用')+' · '+t('最长等待（秒）')+': '+state.config.wait_ms/1000+' · '+t('全局排队上限')+': '+state.config.queue_limit;
    $('api-admission-summary').textContent+=' · '+t('容量改派')+': '+Number(state.counters.rerouted||0).toLocaleString();
    const assigned=new Set(state.config.pools.flatMap(pool=>pool.channels));
    const unassigned=channels.filter(channel=>channel.status!==2&&!assigned.has(channel.id)).length;
    if(state.config.enabled&&unassigned)$('api-admission-summary').textContent+=' · '+t('尚未分配容量池的渠道')+': '+unassigned;
    const rows=$('api-admission-pool-rows');rows.replaceChildren();
    for(const pool of state.config.pools){
      const tr=node('tr'),counts=state.pools[pool.id]||{};
      for(const [index,value] of [pool.name,pool.channels.map(id=>channels.find(row=>row.id===id)?.name||'#'+id).join('、'),pool.limit,counts.active||0,counts.waiting||0].entries()){
        const td=node('td',value);if(index<2)td.dataset.i18nSkip='';tr.append(td);
      }
      rows.append(tr);
    }
    if(!rows.children.length){const td=node('td',t('尚未设置容量池'));td.colSpan=5;const tr=node('tr');tr.append(td);rows.append(tr);}
  }
  async function refresh(force=false){
    if(!visible()||saving||(loading&&!force))return;
    abort?.abort();abort=new AbortController();const version=++sequence;loading=true;$('api-admission-refresh').disabled=true;
    try{
      const [result,list]=await Promise.all([request('/api/admin/api2api/admission',{signal:abort.signal}),request('/api/admin/api2api/channels',{signal:abort.signal})]);
      if(version!==sequence||!visible())return;
      state=result;channels=list.items;$('api-admission-feedback').textContent='';render();
    }catch(error){if(version===sequence&&error.name!=='AbortError'){state=null;$('api-admission-state').hidden=true;$('api-admission-feedback').textContent=t(error.message);$('api-admission-edit').disabled=true;}}
    finally{if(version===sequence){loading=false;$('api-admission-refresh').disabled=false;}}
  }
  function data(){
    const user_limits={};form.querySelectorAll('[data-admission-user]').forEach(input=>{if(input.value!=='')user_limits[input.dataset.admissionUser]=Number(input.value);});
    return {enabled:$('api-admission-enabled').checked,user_limit:Number($('api-admission-user-limit').value),queue_limit:Number($('api-admission-queue-limit').value),
      user_queue_limit:Number($('api-admission-user-queue').value),wait_ms:Math.round(Number($('api-admission-wait').value)*1000),user_limits,
      pools:[...$('api-admission-pool-editors').children].map(row=>({id:row.dataset.poolId,name:row.querySelector('[data-pool-name]').value.trim(),limit:Number(row.querySelector('[data-pool-limit]').value),channels:[...row.querySelectorAll('[data-pool-channel]:checked')].map(input=>Number(input.dataset.poolChannel))}))};
  }
  function updateChannels(){
    const claimed=new Map();form.querySelectorAll('[data-pool-channel]:checked').forEach(input=>claimed.set(input.dataset.poolChannel,input.closest('[data-pool-id]').dataset.poolId));
    form.querySelectorAll('[data-pool-channel]').forEach(input=>{input.disabled=claimed.has(input.dataset.poolChannel)&&claimed.get(input.dataset.poolChannel)!==input.closest('[data-pool-id]').dataset.poolId;});
  }
  function addPool(pool={id:'pool_'+crypto.randomUUID().replaceAll('-',''),name:'',limit:4,channels:[]}){
    const row=node('div');row.className='api-admission-pool';row.dataset.poolId=pool.id;
    const heading=node('div');heading.className='api-admission-pool-heading';
    for(const [label,kind,value] of [['容量池名称','name',pool.name],['并发上限','limit',pool.limit]]){
      const field=node('label',t(label)),input=node('input');input.dataset[kind==='name'?'poolName':'poolLimit']='';input.required=true;input.value=value;
      if(kind==='name'){input.maxLength=80;}else{input.type='number';input.min='1';input.max='10000';}
      field.append(input);heading.append(field);
    }
    const remove=node('button','×');remove.type='button';remove.className='api-icon-button';remove.title=t('删除容量池');remove.setAttribute('aria-label',t('删除容量池'));remove.addEventListener('click',()=>{row.remove();updateChannels();});heading.append(remove);row.append(heading);
    const list=node('div');list.className='api-admission-channel-list';
    const available=[...channels];for(const id of pool.channels)if(!available.some(item=>item.id===id))available.push({id,name:t('已删除渠道')+' #'+id});
    for(const channel of available){const label=node('label');label.className='api-admission-check';const input=node('input');input.type='checkbox';input.dataset.poolChannel=channel.id;input.checked=pool.channels.includes(channel.id);const name=node('span',channel.name);name.dataset.i18nSkip='';label.append(input,name);list.append(label);}
    row.append(list);$('api-admission-pool-editors').append(row);updateChannels();return row;
  }
  function edit(){
    if(!state)return;
    const cfg=state.config;form.dataset.revision=state.revision;
    $('api-admission-enabled').checked=cfg.enabled;
    for(const [id,value] of [['user-limit',cfg.user_limit],['queue-limit',cfg.queue_limit],['user-queue',cfg.user_queue_limit],['wait',cfg.wait_ms/1000]])$('api-admission-'+id).value=value;
    $('api-admission-pool-editors').replaceChildren();cfg.pools.forEach(pool=>addPool(pool));
    const users=$('api-admission-user-rows');users.replaceChildren();
    for(const user of state.users){const row=node('tr'),field=node('td'),input=node('input');input.type='number';input.min='0';input.max='1000';input.placeholder=t('跟随默认');input.value=cfg.user_limits[user.id]??'';input.dataset.admissionUser=user.id;input.setAttribute('aria-label',user.username+' · '+t('并发上限'));field.append(input);const name=node('td',user.username);name.dataset.i18nSkip='';row.append(name,field);users.append(row);}
    $('api-admission-save-feedback').textContent='';$('api-admission-discard').hidden=true;initial=JSON.stringify(data());dialog.showModal();$('api-admission-user-limit').focus();
  }
  function close(){
    if(saving)return;
    if(JSON.stringify(data())!==initial){$('api-admission-discard').hidden=false;$('api-admission-keep').focus();return;}
    dialog.close();
  }
  form.addEventListener('change',updateChannels);
  $('api-admission-add-pool').addEventListener('click',()=>addPool().querySelector('input').focus());
  $('api-admission-edit').addEventListener('click',edit);$('api-admission-refresh').addEventListener('click',()=>refresh(true));
  $('api-admission-close').addEventListener('click',close);$('api-admission-cancel').addEventListener('click',close);
  $('api-admission-keep').addEventListener('click',()=>{$('api-admission-discard').hidden=true;$('api-admission-save').focus();});
  $('api-admission-discard-confirm').addEventListener('click',()=>dialog.close());
  dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
  dialog.addEventListener('close',()=>{$('api-admission-discard').hidden=true;if(visible())$('api-admission-edit').focus();});
  form.addEventListener('submit',async event=>{
    event.preventDefault();if(saving||!form.reportValidity())return;
    const cfg=data();
    if(cfg.pools.some(pool=>!pool.channels.length)){$('api-admission-save-feedback').textContent=t('每个容量池至少选择一个渠道');return;}
    saving=true;$('api-admission-save').disabled=true;$('api-admission-save-feedback').textContent=t('正在保存…');
    try{
      const result=await request('/api/admin/api2api/admission',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({expected_revision:Number(form.dataset.revision),config:cfg})});
      if(!admin)return;state=result;initial=JSON.stringify(cfg);render();dialog.close();$('api-admission-feedback').textContent=t('并发规则已保存');
    }catch(error){$('api-admission-save-feedback').textContent=t(error.message);}
    finally{saving=false;$('api-admission-save').disabled=false;}
  });
  function activate(name){active=name==='settings';if(visible())refresh();else{abort?.abort();sequence++;loading=false;if(dialog.open)dialog.close();}}
  window.addEventListener('hashchange',()=>activate(active?'settings':''));
  document.addEventListener('visibilitychange',()=>{if(visible())refresh();});
  document.addEventListener('site:language',render);
  window.ApiAdmissionView={start(value){admin=!!value;if(timer)clearInterval(timer);timer=admin?setInterval(()=>refresh(),5000):null;if(!admin){state=null;activate('');$('api-admission-state').hidden=true;$('api-admission-edit').disabled=true;}},activate,refresh};
})();
