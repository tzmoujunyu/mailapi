(() => {
  const $=id=>document.getElementById(id),card=$('api-flow-card');
  if(!card)return;
  const t=text=>window.SiteLanguage?.t(text)||text,ns='http://www.w3.org/2000/svg';
  const kinds=['provider','upstream_key','user_key','user'];
  const headings=['中转站','上游 API Key','用户 API Key','用户'];
  const colors=['#8268d8','#548be0','#28a49d','#c5829e'];
  const svg=$('api-flow-svg'),viewport=$('api-flow-viewport'),tip=$('api-flow-tooltip');
  const dialog=$('api-flow-dialog'),content=$('api-flow-content'),inline=$('api-flow-inline');
  let data=null,graph=null,layer=null,tab='overview',metric='requests',started=false;
  let abort=null,sequence=0,loading=false,loadedAt=0,pending=null,selected=null,drag=null,suppressClick=false;
  let width=1100,height=440,layoutWidth=1100,layoutHeight=440,fitScale=1,scale=1,x=0,y=0;
  const number=value=>Number(value||0).toLocaleString(document.documentElement.lang==='en'?'en-US':'zh-CN');
  const visible=()=>tab==='overview'&&location.hash==='#view-api2api'&&card.isConnected&&!document.hidden;
  function element(name,attributes={},text){
    const node=document.createElementNS(ns,name);
    Object.entries(attributes).forEach(([key,value])=>node.setAttribute(key,String(value)));
    if(text!==undefined)node.textContent=text;
    return node;
  }
  function shorten(value){
    let result='',length=0;
    for(const char of value){length+=char.codePointAt(0)>255?2:1;if(length>24)return result+'…';result+=char;}
    return result;
  }
  function message(text){
    $('api-flow-empty').textContent=t(text);$('api-flow-empty').hidden=false;svg.toggleAttribute('hidden',true);tip.hidden=true;
  }
  function transform(){
    layer?.setAttribute('transform',`translate(${x},${y}) scale(${scale})`);
    $('api-flow-scale').textContent=Math.round(scale*100)+'%';
    $('api-flow-zoom-out').disabled=scale<=Math.min(.2,fitScale)+.001;
    $('api-flow-zoom-in').disabled=scale>=4;
  }
  function fit(){
    fitScale=Math.min(1,width/layoutWidth,height/layoutHeight);scale=fitScale;x=(width-layoutWidth*scale)/2;y=0;transform();
  }
  function zoom(factor,point={x:width/2,y:height/2}){
    if(!layer)return;
    const next=Math.max(Math.min(.2,fitScale),Math.min(4,scale*factor)),ratio=next/scale;
    x=point.x-(point.x-x)*ratio;y=point.y-(point.y-y)*ratio;scale=next;tip.hidden=true;transform();
  }
  function point(event){
    const rect=svg.getBoundingClientRect();
    return {x:(event.clientX-rect.left)*width/(rect.width||width),y:(event.clientY-rect.top)*height/(rect.height||height)};
  }
  function related(target){
    if(!data)return null;
    const matches=data.paths.filter(path=>typeof target==='string'?path.nodes.includes(target):target.source?
      path.nodes.some((id,i)=>id===target.source.id&&path.nodes[i+1]===target.target.id):path.nodes.includes(target.id));
    return {nodes:new Set(matches.flatMap(path=>path.nodes)),edges:new Set(matches.flatMap(path=>path.nodes.slice(0,-1).map((id,i)=>id+'|'+path.nodes[i+1])))};
  }
  function highlight(target){
    const active=target?related(target):null;
    svg.querySelectorAll('[data-flow-node]').forEach(node=>node.classList.toggle('is-muted',!!active&&!active.nodes.has(node.dataset.flowNode)));
    svg.querySelectorAll('[data-flow-edge]').forEach(node=>{
      const included=!!active&&active.edges.has(node.dataset.flowEdge);
      node.classList.toggle('is-muted',!!active&&!included);node.classList.toggle('is-highlighted',included);
    });
  }
  function tooltip(target,event){
    tip.replaceChildren();
    const title=document.createElement('strong');title.textContent=target.source?`${target.source.label} → ${target.target.label}`:target.label;tip.append(title);
    if(target.detail){const detail=document.createElement('p');detail.textContent=target.detail;tip.append(detail);}
    const requests=target.requests,tokens=target.tokens,share=data.totals[metric]?target[metric]/data.totals[metric]*100:0;
    const list=document.createElement('dl');
    for(const [name,value] of [[t('请求次数'),number(requests)],['Token',number(tokens)],[t('占全站所选时段'),share.toFixed(1)+'%']]){
      const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=name;dd.textContent=value;list.append(dt,dd);
    }
    tip.append(list);tip.hidden=false;
    const rect=viewport.getBoundingClientRect(),left=event?.clientX?event.clientX-rect.left+14:24,top=event?.clientY?event.clientY-rect.top+14:40;
    tip.style.left=Math.max(8,Math.min(left,(rect.width||width)-(tip.offsetWidth||260)-10))+'px';
    tip.style.top=Math.max(8,Math.min(top,(rect.height||height)-(tip.offsetHeight||130)-10))+'px';
  }
  function inspect(node,target){
    const enter=event=>{if(drag)return;highlight(target);tooltip(target,event);};
    const leave=()=>{tip.hidden=true;highlight(selected);};
    node.addEventListener('pointerenter',enter);node.addEventListener('pointermove',event=>{if(!drag)tooltip(target,event);});
    node.addEventListener('pointerleave',leave);node.addEventListener('focus',enter);node.addEventListener('blur',leave);
    node.addEventListener('click',()=>{
      if(suppressClick)return;
      selected=selected===target?null:target;highlight(selected);$('api-flow-clear').hidden=!selected;
    });
    node.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();node.dispatchEvent(new MouseEvent('click',{bubbles:true}));}});
  }
  function render(){
    tip.hidden=true;selected=null;$('api-flow-clear').hidden=true;
    svg.setAttribute('aria-label',t('全站 API 调用流向桑基图'));
    if(!data)return;
    $('api-flow-summary').textContent=`${t('全站')} · ${number(data.totals.requests)} ${t('次调用')} · ${number(data.totals.tokens)} Token`;
    const instant=new Date(data.generated_at*1000).toLocaleTimeString(document.documentElement.lang==='en'?'en-US':'zh-CN',{hour:'2-digit',minute:'2-digit'});
    $('api-flow-updated').textContent=t('更新于')+' '+instant;
    const notes={historical_keys:'部分历史记录未保留密钥关联，已明确标注。',missing_channels:'部分历史渠道已删除，未推断其服务商。',multi_key_pools:'多密钥池按渠道合并，未细分到池内单个 Key。'};
    $('api-flow-limitations').textContent=(data.limitations||[]).map(key=>t(notes[key]||'')).join(' ');
    const paths=data.paths.filter(path=>path[metric]>0);
    if(!paths.length){graph=null;message(data.totals.requests?'所选时段没有 Token 用量，请切换请求次数。':'所选时段暂无本站调用流向，网关聚合可能有延迟。');return;}
    if(!window.MilvlgSankey){message('流向图组件未加载，请刷新页面。');return;}
    width=viewport.clientWidth||1100;layoutWidth=Math.max(920,width);height=viewport.clientHeight||(dialog.open?700:440);
    const used=new Set(paths.flatMap(path=>path.nodes));
    const nodes=data.nodes.filter(node=>used.has(node.id)).map(node=>({...node,stage:kinds.indexOf(node.kind),requests:0,tokens:0}));
    const lookup=new Map(nodes.map(node=>[node.id,node])),edges=new Map();
    for(const path of paths){
      for(const id of path.nodes){const node=lookup.get(id);node.requests+=path.requests;node.tokens+=path.tokens;}
      path.nodes.slice(0,-1).forEach((source,i)=>{
        const target=path.nodes[i+1],key=source+'|'+target;
        if(!edges.has(key))edges.set(key,{source,target,requests:0,tokens:0});
        const edge=edges.get(key);edge.requests+=path.requests;edge.tokens+=path.tokens;edge.value=edge[metric];
      });
    }
    layoutHeight=Math.max(height,Math.max(...kinds.map(kind=>nodes.filter(n=>n.kind===kind).length))*36+90);
    graph=window.MilvlgSankey.sankey().nodeId(node=>node.id).nodeAlign(node=>node.stage).nodeWidth(11).nodePadding(28)
      .extent([[22,56],[layoutWidth-172,layoutHeight-24]]).iterations(8)({nodes,links:[...edges.values()]});
    svg.replaceChildren();svg.setAttribute('viewBox',`0 0 ${width} ${height}`);svg.setAttribute('preserveAspectRatio','none');svg.toggleAttribute('hidden',false);$('api-flow-empty').hidden=true;
    const defs=element('defs');svg.append(defs);layer=element('g');svg.append(layer);
    kinds.forEach((kind,i)=>{
      const first=graph.nodes.find(node=>node.kind===kind);if(!first)return;
      layer.append(element('text',{x:first.x0,y:25,class:'flow-stage'},t(headings[i])));
    });
    const links=element('g'),bars=element('g');layer.append(links,bars);
    graph.links.forEach((link,i)=>{
      const gradient=element('linearGradient',{id:`api-flow-gradient-${i}`,gradientUnits:'userSpaceOnUse',x1:link.source.x1,x2:link.target.x0,y1:0,y2:0});
      gradient.append(element('stop',{offset:'0%','stop-color':colors[link.source.stage]}),element('stop',{offset:'100%','stop-color':colors[link.target.stage]}));defs.append(gradient);
      const path=element('path',{d:window.MilvlgSankey.sankeyLinkHorizontal()(link),class:'flow-link',stroke:`url(#api-flow-gradient-${i})`,'stroke-width':Math.max(.5,link.width),
        'data-flow-edge':link.source.id+'|'+link.target.id,tabindex:0,role:'button','aria-label':`${link.source.label} → ${link.target.label}: ${number(link.requests)} ${t('次调用')}, ${number(link.tokens)} Token`});
      inspect(path,link);links.append(path);
    });
    graph.nodes.forEach(node=>{
      const middle=(node.y0+node.y1)/2,group=element('g',{class:'flow-node','data-flow-node':node.id,tabindex:0,role:'button','aria-label':`${node.label}, ${number(node.requests)} ${t('次调用')}, ${number(node.tokens)} Token`});
      group.append(element('rect',{x:node.x0-3,y:middle-Math.max(16,node.y1-node.y0)/2,width:18,height:Math.max(16,node.y1-node.y0),fill:'transparent'}));
      group.append(element('rect',{x:node.x0,y:node.y0,width:11,height:Math.max(1,node.y1-node.y0),rx:3,fill:colors[node.stage],class:'flow-node-bar'}));
      const text=element('text',{x:node.x1+9,y:middle-(node.detail?3:0),class:'flow-node-name','dominant-baseline':'middle'},shorten(node.label));group.append(text);
      if(node.detail)group.append(element('text',{x:node.x1+9,y:middle+13,class:'flow-node-detail'},shorten(node.detail)+(node.revoked?' · '+t('已撤销'):'')));
      inspect(group,node);bars.append(group);
    });
    fit();
  }
  async function refresh(force=false){
    if(!started||!visible())return;
    if(loading&&!force)return pending;
    if(!force&&data&&Date.now()-loadedAt<45000)return;
    abort?.abort();abort=new AbortController();const current=++sequence,period=$('api-flow-period').value;
    loading=true;viewport.setAttribute('aria-busy','true');$('api-flow-reload').disabled=true;
    if(!data)message('正在加载调用流向…');
    pending=(async()=>{
      try{
        const response=await fetch('/api/api2api/flow?'+new URLSearchParams({period}),{cache:'no-store',signal:abort.signal});
        const result=await response.json();
        if(!response.ok)throw new Error(result.detail||t('流向加载失败，请稍后重试。'));
        if(current!==sequence||!visible())return;
        if(!Array.isArray(result.nodes)||!Array.isArray(result.paths)||!result.totals)throw new Error(t('流向统计格式无效。'));
        data=result;loadedAt=Date.now();render();
      }catch(error){
        if(current===sequence&&error.name!=='AbortError'){
          data=null;graph=null;layer=null;$('api-flow-summary').textContent='—';$('api-flow-updated').textContent='';$('api-flow-limitations').textContent='';message(error.message);
        }
      }finally{
        if(current===sequence){loading=false;viewport.setAttribute('aria-busy','false');$('api-flow-reload').disabled=false;}
      }
    })();
    return pending;
  }
  function navigation(){
    if(visible())refresh();
    else{abort?.abort();sequence++;loading=false;tip.hidden=true;if(dialog.open)dialog.close();}
  }
  $('api-flow-period').addEventListener('change',()=>{data=null;graph=null;layer=null;message('正在加载调用流向…');refresh(true);});
  card.querySelectorAll('[data-flow-metric]').forEach(button=>button.addEventListener('click',()=>{
    metric=button.dataset.flowMetric;card.querySelectorAll('[data-flow-metric]').forEach(node=>node.setAttribute('aria-pressed',String(node===button)));render();
  }));
  $('api-flow-reload').addEventListener('click',()=>refresh(true));
  $('api-flow-zoom-in').addEventListener('click',()=>zoom(1.25));$('api-flow-zoom-out').addEventListener('click',()=>zoom(.8));$('api-flow-fit').addEventListener('click',fit);
  $('api-flow-clear').addEventListener('click',()=>{selected=null;tip.hidden=true;highlight(null);$('api-flow-clear').hidden=true;});
  $('api-flow-expand').addEventListener('click',()=>{
    inline.style.minHeight=content.getBoundingClientRect().height+'px';$('api-flow-dialog-body').append(content);dialog.showModal();render();$('api-flow-close').focus({preventScroll:true});
  });
  $('api-flow-close').addEventListener('click',()=>dialog.close());
  dialog.addEventListener('click',event=>{if(event.target!==dialog)return;const r=dialog.getBoundingClientRect();if(event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom)dialog.close();});
  dialog.addEventListener('close',()=>{inline.append(content);inline.style.minHeight='';render();if(card.isConnected)$('api-flow-expand').focus({preventScroll:true});});
  svg.addEventListener('wheel',event=>{if(event.ctrlKey||event.metaKey){event.preventDefault();zoom(event.deltaY<0?1.12:1/1.12,point(event));}},{passive:false});
  svg.addEventListener('pointerdown',event=>{if(event.button!==0)return;drag={...point(event),startX:x,startY:y};suppressClick=false;});
  svg.addEventListener('pointermove',event=>{
    if(!drag)return;const p=point(event),dx=p.x-drag.x,dy=p.y-drag.y;
    if(!suppressClick){if(Math.abs(dx)+Math.abs(dy)<=4)return;suppressClick=true;svg.setPointerCapture?.(event.pointerId);}
    x=drag.startX+dx;y=drag.startY+dy;tip.hidden=true;svg.classList.add('is-dragging');transform();
  });
  const endDrag=()=>{drag=null;svg.classList.remove('is-dragging');setTimeout(()=>{suppressClick=false;},0);};
  svg.addEventListener('pointerup',endDrag);svg.addEventListener('pointercancel',endDrag);
  svg.addEventListener('click',event=>{if(!suppressClick&&event.target===svg)$('api-flow-clear').click();});
  svg.addEventListener('keydown',event=>{if(event.key==='+'||event.key==='='){event.preventDefault();zoom(1.25);}else if(event.key==='-'){event.preventDefault();zoom(.8);}else if(event.key==='0'){event.preventDefault();fit();}});
  if(typeof ResizeObserver==='function')new ResizeObserver(()=>{if(visible()&&data)render();}).observe(viewport);
  document.addEventListener('site:language',render);
  window.addEventListener('hashchange',navigation);
  window.ApiFlowView={start(){started=true;},activate(name){tab=name;navigation();},refresh};
})();
