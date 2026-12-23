/* Finance controller shares the cached test-features page lifecycle. */
const financeController = (() => {
  const $ = id => document.getElementById(id);
  const html = value => { const node = document.createElement('span'); node.textContent = value == null ? '' : String(value); return node.innerHTML; };
  const t = value => window.SiteLanguage?.t(value) || value;
  const ui = value => `<span data-ui-text>${html(t(value))}</span>`;
  const money = cents => `${(cents / 100).toFixed(2)} ${t('元')}`;
  const currency = cents => new Intl.NumberFormat(document.documentElement.lang === 'en' ? 'en-US' : 'zh-CN', {style:'currency',currency:'CNY'}).format(cents/100);
  const cents = item => item.amount_cents ?? Math.round(Number(item.amount) * 100);
  const names = {pending:'待审核', approved:'已通过', rejected:'已驳回', cancelled:'已撤销', submitted:'提交申请', edited:'修改申请', resubmitted:'修改后重新提交', legacy:'旧申请导入'};
  const colors = ['#6558ed', '#28b9da', '#23b98c', '#f1a547', '#e67392', '#8798b4'];
  const pill = status => `<span class="status-pill status-${html(status)}" data-ui-text>${html(t(names[status] || status))}</span>`;
  const localDay = value => { const d = new Date(value); return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`; };
  const date = value => value ? new Date(value).toLocaleString(document.documentElement.lang === 'en' ? 'en-US' : 'zh-CN') : '—';
  const identity = item => `${item.username || ''}${item.user_note ? `（${item.user_note}）` : ''}`;
  const delegateNote = item => item.submitted_on_behalf ? `<small class="fin-delegate"><span data-ui-text>${t('由')}</span> ${html(item.submitted_by_name)} <span data-ui-text>${t('代替申请')}</span></small>` : '';
  const payer = item => html(identity(item)) + delegateNote(item);
  const groupKey = item => item.expense_group_id || `legacy:${item.expense_group_name || '未分组'}`;
  let admin = false, tab = 'mine', mine = [], all = [], history = [], announcements = [], groups = [], review = null, page = 1;
  let selected = new Set(), loading = null;
  let noticePage = 1, adminNoticePage = 1;
  let reportAbort = null;
  let detailAbort = null, detailSequence = 0, detailItem = null, detailEvent = null, detailScroll = 0;
  let accountName = '', proxyActive = false, payers = [], payerAbort = null, payerSequence = 0;
  const request = async (url, options={}) => {
    const response = await fetch(url, {cache:'no-store', ...options});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw Object.assign(new Error(t(data.detail || '请求失败')), {code:data.code,status:response.status});
    if(options.method&&options.method!=='GET'&&!/^\/api\/admin\/finance\/users\/[^/]+\/profile$/.test(url))document.dispatchEvent(new CustomEvent('finance:notifications-changed'));
    return data;
  };
  const json = (method, body) => ({method, headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
  const error = (id, value='') => { $(id).textContent = t(value); };
  const show = id => { const dialog = $(id); if (!dialog.open) { if(id==='fin-detail-dialog')detailScroll=window.scrollY;dialog.showModal(); } };
  const hide = id => id==='finance-dialog'&&window.FinanceDrafts ? window.FinanceDrafts.close() : $(id).close();
  document.querySelectorAll('#view-finance .fin-dialog').forEach(dialog => {
    let startedOutside = false;
    const outside = event => {
      const rect = dialog.getBoundingClientRect();
      return event.target === dialog && (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom);
    };
    dialog.addEventListener('pointerdown', event => { startedOutside = outside(event); });
    dialog.addEventListener('click', event => {
      if (startedOutside && outside(event)) hide(dialog.id);
      startedOutside = false;
    });
  });
  const currentItems = () => tab === 'mine' ? mine : tab === 'history' ? history.map(event => ({...event.snapshot, status:event.action, event, search_note:event.note, search_actor:event.actor_name})) : all;
  function options(id, values, label) {
    const previous = $(id).value;
    $(id).innerHTML = `<option value="">${html(t(label))}</option>` + [...new Map(values).entries()].map(([key,name]) => `<option value="${html(key)}" data-i18n-skip>${html(name)}</option>`).join('');
    if ([...$(id).options].some(option => option.value === previous)) $(id).value = previous;
  }
  function period() {
    const value = $('fin-period').value, now = new Date(), start = new Date(now);
    if (value === 'day') start.setHours(0,0,0,0);
    if (value === 'week') start.setDate(now.getDate() - ((now.getDay()+6)%7));
    if (value === 'month') start.setDate(1);
    $('fin-from').disabled = $('fin-to').disabled = value !== 'custom';
    $('fin-custom-range').hidden = value !== 'custom';
    $('fin-from').value = value === 'all' ? '' : value === 'custom' ? $('fin-from').value : localDay(start);
    $('fin-to').value = value === 'all' ? '' : value === 'custom' ? $('fin-to').value : localDay(now);
  }
  function filtered() {
    const query = $('fin-search').value.trim().toLocaleLowerCase(), status = $('fin-status').value;
    const from = $('fin-from').value, to = $('fin-to').value;
    const min = $('fin-min').value, max = $('fin-max').value;
    return currentItems().filter(item => {
      const day = localDay(item.event?.created_at || item.created_at);
      const text = [item.id, item.project, item.username, item.user_note, ...(item.groups || []), item.expense_group_name, item.review_note, item.search_note, item.search_actor].join(' ').toLocaleLowerCase();
      return (!query || text.includes(query)) && (status === 'all' || status === item.status)
        && (!from || day >= from) && (!to || day <= to) && (!from || !to || from <= to)
        && (min === '' || cents(item) >= Math.round(Number(min)*100)) && (max === '' || cents(item) <= Math.round(Number(max)*100))
        && (tab === 'mine' || !$('fin-group').value || groupKey(item) === $('fin-group').value)
        && (tab === 'mine' || !$('fin-user').value || item.username === $('fin-user').value)
        && (tab !== 'history' || !$('fin-reviewer').value || item.event.actor_id === $('fin-reviewer').value);
    });
  }
  function fileLink(item, kind, event=null) {
    if(item.application_type==='no_invoice'&&kind!=='note')return kind==='invoice'?ui('无发票'):ui('无需支付记录');
    const files = (item.files || []).filter(file => file.kind === kind);
    if (!files.length) return `<span class="fin-secondary" data-ui-text>${t('未上传')}</span>`;
    return files.map((file,index)=>{
      const url = `/api/finance/applications/${encodeURIComponent(item.id)}/download?kind=${kind}${event ? `&event_id=${encodeURIComponent(event.id)}` : ''}${files.length>1?'&file_id='+encodeURIComponent(file.id):''}`;
      const label = kind === 'note' ? '备注图片' : kind === 'payment' ? '支付记录' : /\.pdf$/i.test(file.original_name) ? 'PDF 发票' : '图片发票';
      return `<a class="fin-file" title="${html(file.original_name)}" href="${url}"><span data-ui-text>${t(label)}${files.length>1?' '+(index+1):''}</span> ↓</a>`;
    }).join(' ');
  }
  function emptyResults(title) {
    const active = $('fin-search').value.trim() || $('fin-status').value !== (tab === 'review' ? 'pending' : 'all')
      || $('fin-period').value !== 'all' || ['min','max','group','user','reviewer'].some(key => $('fin-'+key).value);
    return `<div class="fin-empty-state"><strong>${html(t(title))}</strong><p>${t(active ? '调整筛选条件后重试。' : '新的记录会显示在这里。')}</p>${active ? `<button type="button" data-fin-reset-filters>${t('重置筛选')}</button>` : ''}</div>`;
  }
  function tableRows(items, own) {
    return items.map(item => `<tr data-item-action="[data-history]" title="${html(t('查看申请详情'))}">
      <td><span class="fin-tag" data-i18n-skip title="${html(t('当前分组'))}: ${html((item.groups || []).join('、') || t('未分组'))}">${html(item.expense_group_name || t('未分组'))}</span></td>
      ${!own ? `<td data-i18n-skip>${payer(item)}</td>` : ''}
      <td class="fin-project" data-i18n-skip>${html(item.project)}<span class="fin-date" title="${html(item.id)}">${html(item.id.slice(0,8))} · ${localDay(item.created_at).slice(5)} · v${item.version || 1}</span>${own?delegateNote(item):''}</td><td class="fin-money">${html(currency(cents(item)))}</td>
      <td>${fileLink(item,'payment')}</td><td>${fileLink(item,'invoice')}${window.FinanceInvoices?.summary(item)||''}</td><td>${pill(item.status)}${item.review_note ? `<small data-i18n-skip>${html(item.review_note)}</small>` : ''}</td>
      <td><div class="actions">
      ${own && ['pending','rejected'].includes(item.status) ? `<button type="button" data-edit-finance="${html(item.id)}">${t(item.status === 'rejected' ? '修改并重提' : '编辑')}</button>` : ''}
      ${own && item.status === 'pending' ? `<button type="button" data-cancel-finance="${html(item.id)}">${t('撤销')}</button>` : ''}
      ${!own && item.status === 'pending' ? `<button type="button" data-review="${html(item.id)}" data-result="approved">${t('通过')}</button><button type="button" data-review="${html(item.id)}" data-result="rejected">${t('驳回')}</button>` : ''}
      <button type="button" data-history="${html(item.id)}">${t('详情')}</button></div></td></tr>`).join('') || `<tr><td colspan="${own ? 7 : 8}">${emptyResults('没有匹配的申请。')}</td></tr>`;
  }
  function historyRows(items) {
    const days = new Map();
    for (const item of items) {
      const day = localDay(item.event.created_at);
      if (!days.has(day)) days.set(day, []);
      days.get(day).push(item);
    }
    return [...days].map(([day, rows]) => `<h3 class="fin-history-day">${html(day)} <small>· ${rows.length} ${t('笔审批')} · ${t('当前有效通过')} ${html(currency(rows.filter(item=>item.event.action==='approved' && item.event.is_current_review).reduce((sum,item)=>sum+cents(item),0)))}</small></h3>
      <div class="card table-wrap"><table aria-label="${html(day)} ${t('审批记录')}"><thead><tr><th>${t('选择')}</th><th>${t('付款人 / 费用归属')}</th><th>${t('报销项目')}</th><th class="fin-money">${t('金额')}</th><th>${t('结果 / 意见')}</th><th>${t('审核人')}</th><th>${t('附件与历史')}</th></tr></thead><tbody>${rows.map(item => {
        const event = item.event;
        return `<tr data-item-action="[data-history]" title="${html(t('查看申请详情'))}"><td>${event.action === 'approved' && event.is_current_review ? `<input class="fin-check" type="checkbox" aria-label="${html(t('选择审批记录'))}" data-select-event="${html(event.id)}" ${selected.has(event.id) ? 'checked' : ''} />` : '—'}</td>
          <td data-i18n-skip>${payer(item)}<span class="fin-date">${html(item.expense_group_name)}</span></td><td class="fin-project" data-i18n-skip>${html(item.project)}<span class="fin-date">${html(item.id.slice(0,8))} · v${event.version}</span></td><td class="fin-money">${html(currency(cents(item)))}</td><td>${pill(event.action)}${event.supersedes_event_id ? `<small data-ui-text>${t('再审核')} · ${t(names[event.previous_status])} → ${t(names[event.action])}</small>` : ''}${event.is_current_review === false ? `<small data-ui-text>${t('已被后续操作替代')}</small>` : ''}<small data-i18n-skip>${html(event.note)}</small></td><td data-i18n-skip>${html(event.actor_name)}<span class="fin-date">${html(date(event.created_at))}</span></td><td><div class="actions">${fileLink(item,'invoice',event)} ${fileLink(item,'payment',event)}${event.is_current_review ? `<button type="button" data-re-review="${html(event.id)}">${t('再审核')}</button>` : ''}<button type="button" data-history="${html(item.id)}">${t('详情')}</button></div></td></tr>`;
      }).join('')}</tbody></table></div>`).join('') || emptyResults('暂无审批记录。');
  }
  function stats(items) {
    const counted = items.filter(item => item.status !== 'cancelled');
    const categories = [['申请总额',counted], ['待审核金额',counted.filter(item=>item.status==='pending')], ['已通过金额',counted.filter(item=>item.status==='approved')], ['已驳回金额',counted.filter(item=>item.status==='rejected')]];
    $('fin-stat-cards').innerHTML = categories.map(([label,rows]) => `<article class="stat"><span class="stat-label" data-ui-text>${t(label)}</span><div class="stat-value">${html(currency(rows.reduce((sum,item)=>sum+cents(item),0)))}</div><small>${rows.length} ${t('笔申请')}</small></article>`).join('');
    const grouped = new Map();
    const days = counted.map(item=>localDay(item.created_at)).sort();
    const monthly = days.length && (new Date(days.at(-1))-new Date(days[0])) / 86400000 > 62;
    for (const item of counted) { const key = localDay(item.created_at).slice(0,monthly ? 7 : 10); grouped.set(key,(grouped.get(key)||0)+cents(item)); }
    const points = [...grouped].sort(([a],[b])=>a.localeCompare(b));
    if (!points.length) $('fin-trend').innerHTML = `<p class="fin-secondary" data-ui-text>${t('所选范围暂无数据。')}</p>`;
    else {
      const maximum=Math.max(...points.map(([,amount])=>amount/100),1), unit=10**Math.floor(Math.log10(maximum)), ceiling=Math.ceil(maximum/unit)*unit;
      const width=660, height=225, left=48, top=24, plotHeight=165, step=(width-left-10)/points.length, barWidth=Math.min(42,step*.58);
      const grid=[0,ceiling/2,ceiling].map(value=>{const y=top+plotHeight-value/ceiling*plotHeight;return `<line x1="${left}" x2="650" y1="${y}" y2="${y}" stroke="var(--fin-line)"/><text x="${left-7}" y="${y+4}" text-anchor="end" fill="var(--fin-muted)" font-size="11">${value.toLocaleString(undefined,{maximumFractionDigits:0})}</text>`;}).join('');
      const bars=points.map(([day,amount],index)=>{const x=left+step*(index+.5),barHeight=amount/100/ceiling*plotHeight;return `<g tabindex="0" role="button" data-fin-chart="trend" aria-label="${html(day)} · ${html(currency(amount))}"><title>${html(day)}: ${html(currency(amount))}</title><rect x="${x-barWidth/2}" y="${top+plotHeight-barHeight}" width="${barWidth}" height="${barHeight}" rx="3" fill="var(--fin-accent)"/></g>${index%Math.ceil(points.length/7)===0?`<text x="${x}" y="212" text-anchor="middle" fill="var(--fin-muted)" font-size="11">${html(day.slice(monthly?0:5))}</text>`:''}`;}).join('');
      $('fin-trend').innerHTML = `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${t('申请金额趋势')}"><text x="40" y="12" text-anchor="end" fill="var(--fin-muted)" font-size="11">${t('元')}</text>${grid}${bars}</svg>` + chartDetails('trend', points);
    }
    const byStatus=$('fin-breakdown').value==='status', breakdown=new Map();
    if (byStatus) for (const status of ['pending','approved','rejected']) breakdown.set(status,0);
    for (const item of counted) { const key=byStatus?item.status:item.expense_group_name || t('未分组');breakdown.set(key,(breakdown.get(key)||0)+cents(item)); }
    const pieces=[...breakdown],total=pieces.reduce((sum,[,value])=>sum+value,0);let offset=0;
    const color=(key,index)=>byStatus?({pending:'var(--fin-text)',approved:'var(--fin-good)',rejected:'var(--fin-bad)'})[key]:colors[index%colors.length];
    const label=key=>byStatus?t(names[key]):key;
    $('fin-breakdown-title').textContent=t(byStatus?'申请状态金额占比':'金额分布');
    $('fin-donut').innerHTML = total ? `<svg class="fin-donut-svg" viewBox="0 0 360 225" role="img" aria-label="${t('金额分布')}">${pieces.map(([key,value],index)=>{const share=value/total*100,circle=value?`<g tabindex="0" role="button" data-fin-chart="donut" aria-label="${html(label(key))} · ${html(currency(value))} · ${share.toFixed(1)}%"><title>${html(label(key))}: ${html(currency(value))} (${share.toFixed(1)}%)</title><circle cx="180" cy="110" r="68" fill="none" stroke="${color(key,index)}" stroke-width="26" pathLength="100" stroke-dasharray="${share} ${100-share}" stroke-dashoffset="${-offset}" transform="rotate(-90 180 110)"/></g>`:'';offset+=share;return circle;}).join('')}<text x="180" y="110" text-anchor="middle" fill="var(--fin-text)" font-size="13" font-weight="600">${html(currency(total))}</text><text x="180" y="130" text-anchor="middle" fill="var(--fin-muted)" font-size="11">${t('不含撤销')}</text></svg><div class="fin-legend">${pieces.map(([key,value],index)=>`<span data-i18n-skip><i style="background:${color(key,index)}"></i>${html(label(key))} ${html(currency(value))} · ${(value/total*100).toFixed(1)}%</span>`).join('')}</div>` + chartDetails('donut',pieces.map(([key,value])=>[label(key),value])) : `<p class="fin-secondary" data-ui-text>${t('所选范围暂无数据。')}</p>`;
    for (const button of document.querySelectorAll('[data-fin-period]')) button.setAttribute('aria-pressed',String(button.dataset.finPeriod===$('fin-period').value));
    let range=[$('fin-from').value,$('fin-to').value].filter(Boolean).join(' – ');
    if($('fin-period').value==='month') range=new Intl.DateTimeFormat(document.documentElement.lang==='en'?'en-US':'zh-CN',{year:'numeric',month:'long'}).format(new Date($('fin-from').value+'T12:00:00'));
    if($('fin-period').value==='day') range=$('fin-from').value;
    $('fin-period-label').textContent=`${range || t('全部时间')} · ${t('按申请提交日')} · ${t('不含撤销')}`;
  }
  function chartDetails(name, rows) {
    return `<details class="fin-chart-details" id="fin-${name}-details"><summary>${t('查看金额明细')}</summary><div class="table-wrap"><table><thead><tr><th>${t(name==='trend'?'日期':'分类')}</th><th class="fin-money">${t('金额')}</th></tr></thead><tbody>${rows.map(([label,value])=>`<tr><td data-i18n-skip>${html(label)}</td><td class="fin-money">${html(currency(value))}</td></tr>`).join('')}</tbody></table></div></details>`;
  }
  function render() {
    const items = filtered();
    if (tab === 'notices') { renderNotices(); return; }
    $('fin-filter-summary').textContent = $('fin-from').value && $('fin-to').value && $('fin-from').value > $('fin-to').value ? t('开始日期不能晚于结束日期。') : tab==='history' ? `${items.length} ${t('笔审批')} · ${t('当前有效通过')} ${currency(items.filter(item=>item.event.action==='approved' && item.event.is_current_review).reduce((sum,item)=>sum+cents(item),0))}` : `${tab==='mine'?t('仅本人')+' · ':''}${items.length} ${t('笔申请')} · ${t('合计')} ${currency(items.reduce((sum,item)=>sum+cents(item),0))}`;
    if (tab === 'stats') { stats(items); return; }
    const pages = Math.max(1,Math.ceil(items.length/25));page=Math.min(page,pages);
    const rows=items.slice((page-1)*25,page*25);
    const target = $(tab==='mine' ? 'finance-rows' : tab==='review' ? 'admin-finance-rows' : 'fin-history-rows');
    target.innerHTML = tab==='history' ? historyRows(rows) : tableRows(rows,tab==='mine');
    const card = tab==='history' ? $('fin-panel-history') : target.closest('.card');card.querySelector('.fin-pager')?.remove();
    if (pages>1) card.insertAdjacentHTML('beforeend',`<nav class="fin-pager" aria-label="${t('报销列表分页')}"><span class="fin-page-count" role="status" aria-live="polite">${(page-1)*25+1}–${Math.min(page*25,items.length)} / ${items.length} ${t('条记录')}</span><button type="button" data-fin-page="-1" ${page===1?'disabled':''}>${t('上一页')}</button><span aria-label="${t('当前页')}">${page} / ${pages}</span><button type="button" data-fin-page="1" ${page===pages?'disabled':''}>${t('下一页')}</button></nav>`);
    const eligible = items.filter(item=>item.event?.action==='approved' && item.event.is_current_review).map(item=>item.event.id);
    selected=new Set([...selected].filter(id=>eligible.includes(id)));
    $('fin-select-all').checked=eligible.length>0 && eligible.every(id=>selected.has(id));
    $('fin-select-all').indeterminate=selected.size>0 && !$('fin-select-all').checked;
    $('finance-batch-download').disabled=!selected.size;
  }
  const preferenceFields=['status','period','from','to','min','max','group','user','reviewer'];
  let preferenceEpoch=0;
  function saveFinancePreferences(){
    preferenceEpoch++;
    if(tab==='notices')return;
    window.ViewPreferences?.save('finance-'+tab,Object.fromEntries(preferenceFields.map(key=>[key,$('fin-'+key).value])));
  }
  async function restoreFinancePreferences(){
    const epoch=++preferenceEpoch,scope=tab;if(scope==='notices')return;
    const saved=await window.ViewPreferences?.read('finance-'+scope);
    if(loading)await loading.catch(()=>{});
    if(epoch!==preferenceEpoch||scope!==tab||!saved)return;
    for(const key of preferenceFields)if(typeof saved[key]==='string'){
      const field=$('fin-'+key);
      if(field.tagName!=='SELECT'||[...field.options].some(option=>option.value===saved[key]))field.value=saved[key];
    }
    period();
    page=1;render();
  }
  function selectTab(value, reset=true, restore=true) {
    tab=value;page=1;selected.clear();
    $('fin-export-menu').hidden=tab==='notices';$('fin-export-menu').open=false;
    $('fin-export-description').textContent=t(tab==='stats'?'导出当前筛选的分组统计':tab==='history'?'导出当前筛选的全部审批记录':'导出当前筛选的全部申请');
    for (const name of ['mine','review','stats','history','notices']) $('fin-panel-'+name).hidden = tab!==name;
    for (const button of $('finance-tabs').querySelectorAll('button')) {
      const selected = button.dataset.finTab === tab;
      button.setAttribute('aria-pressed', String(selected));
      button.setAttribute('aria-selected', String(selected));
      button.tabIndex = selected ? 0 : -1;
    }
    $('finance-filter-card').hidden=tab==='notices';
    $('fin-search').closest('label').hidden=tab==='notices';
    const destination=tab==='notices' ? $('fin-filter-parking') : $('fin-panel-'+tab).querySelector('.fin-filter-slot');
    destination.append($('finance-filter-card'));
    $('fin-refresh').hidden=tab!=='review';
    $('fin-reviewer-filter').hidden=tab!=='history';
    document.querySelectorAll('.fin-admin-filter').forEach(el=>el.classList.toggle('hidden',!admin || tab==='mine'));
    if (reset) { $('fin-more-filters').open=false;$('fin-search').value='';$('fin-status').value=tab==='review'?'pending':'all';$('fin-period').value=tab==='stats'?'month':'all';$('fin-min').value=$('fin-max').value=$('fin-group').value=$('fin-user').value=$('fin-reviewer').value='';period(); }
    render();
    if(reset && restore)restoreFinancePreferences();
  }
  function noticeSummary(item) {
    return `<button class="fin-link fin-notice-history-title" type="button" data-read-notice="${html(item.id)}" data-i18n-skip>${html(item.title)}</button><div class="fin-notice-history-meta">${item.pinned?`<span class="fin-tag fin-pin">${t('置顶')}</span>`:''}<time class="fin-secondary" data-i18n-skip>${html(date(item.updated_at))}</time></div><p class="fin-secondary" data-i18n-skip>${html(item.body.replace(/\s+/g,' ').slice(0,120))}</p>`;
  }
  function renderNotices() {
    const latest=announcements.slice(0,3);
    $('announcements').innerHTML=`<div class="fin-notice-list">${latest.length ? latest.map(item=>`<div class="fin-notice-item" data-item-action="[data-read-notice]" title="${html(t('公告详情'))}"><span class="fin-tag ${item.pinned?'fin-pin':''}" data-ui-text>${t(item.pinned?'置顶公告':'财务公告')}</span><button class="fin-notice-title" type="button" data-read-notice="${html(item.id)}" data-i18n-skip>${html(item.title)}</button></div>`).join('') : `<span class="fin-notice-title fin-secondary" data-ui-text>${t('暂无公告。')}</span>`}</div><button class="fin-link" type="button" id="fin-notice-history">${t('历史公告')} →</button>`;
    renderAdminNotices();
    if($('fin-notice-history-dialog').open)renderNoticeHistory();
  }
  function renderAdminNotices() {
    const query=$('fin-admin-notice-search').value.trim().toLocaleLowerCase();
    const matches=announcements.filter(item=>(item.title+' '+item.body).toLocaleLowerCase().includes(query));
    const pages=Math.max(1,Math.ceil(matches.length/10));adminNoticePage=Math.max(1,Math.min(adminNoticePage,pages));
    const list=$('admin-announcements');
    list.innerHTML=matches.slice((adminNoticePage-1)*10,adminNoticePage*10).map(item=>`<article class="fin-notice-history-item announcement-admin-item" data-item-action="[data-read-notice]" title="${html(t('公告详情'))}"><div>${noticeSummary(item)}</div><div class="actions"><button class="fin-link" type="button" data-edit-notice="${html(item.id)}">${t('编辑')}</button><button class="fin-link" type="button" data-pin-notice="${html(item.id)}">${t(item.pinned?'取消置顶':'置顶')}</button><button class="fin-link" type="button" data-delete-notice="${html(item.id)}">${t('删除')}</button></div></article>`).join('')||`<p class="fin-secondary">${t(query?'没有匹配的公告，请尝试其他关键词':'暂无公告。')}</p>`;
    list.scrollTop=0;
    $('fin-admin-notice-count').textContent=`${matches.length} ${t('条公告')}`;
    $('fin-admin-notice-page').textContent=`${adminNoticePage} / ${pages}`;
    $('fin-admin-notice-prev').disabled=adminNoticePage===1;$('fin-admin-notice-next').disabled=adminNoticePage===pages;
  }
  function renderNoticeHistory() {
    const query=$('fin-notice-search').value.trim().toLocaleLowerCase();
    const matches=announcements.filter(item=>(item.title+' '+item.body).toLocaleLowerCase().includes(query));
    const pages=Math.max(1,Math.ceil(matches.length/10));noticePage=Math.max(1,Math.min(noticePage,pages));
    const list=$('fin-notice-history-list');
    list.innerHTML=matches.slice((noticePage-1)*10,noticePage*10).map(item=>`<article class="fin-notice-history-item" data-item-action="[data-read-notice]" title="${html(t('公告详情'))}">${noticeSummary(item)}</article>`).join('')||`<p class="fin-secondary">${t(query?'没有匹配的公告，请尝试其他关键词':'暂无公告。')}</p>`;
    list.scrollTop=0;
    $('fin-notice-history-count').textContent=`${matches.length} ${t('条公告')}`;
    $('fin-notice-history-page').textContent=`${noticePage} / ${pages}`;
    $('fin-notice-prev').disabled=noticePage===1;$('fin-notice-next').disabled=noticePage===pages;
  }
  function openNoticeHistory() {
    $('fin-notice-search').value='';noticePage=1;renderNoticeHistory();show('fin-notice-history-dialog');
  }
  async function load() {
    if (loading) return loading;
    loading=(async()=>{
      const endpoints=['/api/finance/applications','/api/finance/announcements','/api/finance/groups'];
      if(admin) endpoints.push('/api/admin/finance/applications','/api/admin/finance/history');
      const values=await Promise.all(endpoints.map(url=>request(url)));
      [mine,announcements,groups]=values.slice(0,3).map(data=>data.items || []);
      if(admin) {all=values[3].items || [];history=values[4].items || [];}
      $('finance-total').textContent=mine.length;
      $('dashboard-pending').textContent=$('finance-pending').textContent=mine.filter(item=>item.status==='pending').length;
      $('finance-approved').textContent=money(mine.filter(item=>item.status==='approved').reduce((sum,item)=>sum+cents(item),0));
      $('dashboard-finance').innerHTML=mine.slice(0,3).map(item=>`<li><span data-i18n-skip>${html(item.project)}<small>${html(money(cents(item)))}</small></span>${pill(item.status)}</li>`).join('') || '<li data-ui-text>暂无报销申请</li>';
      if(admin) {$('dashboard-review-link').classList.remove('hidden');$('dashboard-review').textContent=all.filter(item=>item.status==='pending').length;}
      options('fin-group',all.map(item=>[groupKey(item),item.expense_group_name || '未分组']),'全部分组');
      options('fin-user',all.map(item=>[item.username,identity(item)]),'全部付款人');
      options('fin-reviewer',history.map(event=>[event.actor_id,event.actor_name]),'全部审核人');
      renderNotices();render();
    })();
    try {await loading;} finally {loading=null;}
  }
  function applicationGroups(currentGroups, item=null) {
    const choices=[...currentGroups];
    if(item?.expense_group_id && !choices.some(group=>group.id===item.expense_group_id)) choices.push({id:item.expense_group_id,name:item.expense_group_name});
    $('fin-expense-group').innerHTML='<option value="">'+t('请选择费用归属')+'</option>'+choices.map(group=>`<option value="${html(group.id)}" data-i18n-skip>${html(group.name)}</option>`).join('');
    $('fin-expense-label').hidden=currentGroups.length<=1;
    $('fin-expense-group').required=currentGroups.length>1;
    $('fin-expense-group').value=item?.expense_group_id || (currentGroups.length===1?currentGroups[0].id:'');
    $('fin-expense-hint').textContent=proxyActive&&!$('fin-payer-user').value?'':currentGroups.length>1?t('多分组账户需选择一个费用归属，金额只计入该分组。'):`${t('费用归属')}：${item?.expense_group_name || currentGroups[0]?.name || t('未分组')}`;
  }
  function renderPayers() {
    const previous=$('fin-payer-user').value,query=$('fin-payer-search').value.trim().toLocaleLowerCase();
    const matches=payers.filter(user=>[user.username,user.note,...user.groups.map(group=>group.name)].join(' ').toLocaleLowerCase().includes(query));
    $('fin-payer-user').innerHTML=`<option value="">${t('请选择付款人')}</option>`+matches.map(user=>`<option value="${html(user.id)}" data-i18n-skip>${html(identity({username:user.username,user_note:user.note}))}</option>`).join('');
    if(matches.some(user=>user.id===previous))$('fin-payer-user').value=previous;
    if(previous!==$('fin-payer-user').value)applicationGroups([]);
    error('fin-payer-status',matches.length?'':'没有匹配的账户');
  }
  async function loadPayers() {
    const abort=new AbortController(),seq=++payerSequence;payerAbort=abort;
    $('fin-payer-user').disabled=true;error('fin-payer-status','正在加载账户…');
    try {
      const data=await request('/api/admin/finance/payers',{signal:abort.signal});
      if(abort.signal.aborted||seq!==payerSequence||!proxyActive||!$('finance-dialog').open)return;
      payers=data.items||[];renderPayers();$('fin-payer-user').disabled=false;
    } catch(e) {if(!abort.signal.aborted&&seq===payerSequence)error('fin-payer-status',e.message);}
  }
  function openApplication(item=null,onBehalf=false,mode=item?.application_type||'invoice') {
    payerAbort?.abort();payerSequence++;payers=[];proxyActive=admin&&onBehalf&&!item;
    $('finance-form').reset();error('fin-form-status');
    $('fin-payer-picker').hidden=!proxyActive;$('fin-payer-user').required=proxyActive;
    $('fin-payer-user').innerHTML=`<option value="">${t('请选择付款人')}</option>`;error('fin-payer-status');
    $('finance-edit-id').value=item?.id || '';$('finance-version').value=item?.version || '';
    $('finance-project').value=item?.project || '';
    $('finance-note').value=item?.application_note || '';
    const manual=mode==='no_invoice';
    $('fin-manual-expense').hidden=!manual;$('fin-invoiced-expense').hidden=manual;
    $('finance-amount').disabled=!manual;$('finance-amount').value=manual?item?.amount||'':'';
    $('finance-note').required=manual;
    $('fin-note-label').textContent=t(manual?'申请备注（必填，至少上传一张聊天截图）':'申请备注（可选）');
    $('finance-note').placeholder=t(manual?'请说明报销事由和申请情况':'填写补充说明');
    $('finance-invoice').required=!manual&&!item;
    $('fin-inv-confirm').disabled=manual;$('fin-confirm-row').hidden=manual;
    $('fin-invoice-label').textContent=t('发票（必选，最多 20 张）');
    $('finance-dialog-title').textContent=t(item ? item.status==='rejected'?'修改并重提':'编辑报销申请':manual?'申请无发票报销':proxyActive?'替用户提交申请':'提交报销申请');
    $('finance-submit').textContent=t(item ? item.status==='rejected'?'修改并重提':'保存修改':'提交申请');
    $('finance-file-hint').textContent=t('申请总金额不超过 10000 元。发票和支付记录各最多 20 个文件。支持 PDF（最多 5 页）、JPG、PNG、WebP，单个文件不超过 10 MB。');
    for(const kind of ['invoice','payment']) {
      const existing=item?.files?.find(file=>file.kind===kind);
      $('fin-'+kind+'-name').textContent=existing?.original_name || '';
      $('fin-'+kind+'-name').title=existing?.original_name || '';
      $('fin-'+kind+'-prompt').textContent=t(kind==='invoice'?'＋ 添加发票 · 最多 20 张':'＋ 添加支付记录 · 最多 20 个');
    }
    applicationGroups(proxyActive?[]:groups,item);
    show('finance-dialog');
    window.FinanceInvoices?.fill(item);
    window.FinanceDrafts?.begin();
    if(proxyActive)return loadPayers();
  }
  function draftFields() {
    return {application_type:$('finance-amount').disabled?'invoice':'no_invoice',amount:$('finance-amount').value,
      project:$('finance-project').value,application_note:$('finance-note').value,expense_group_id:$('fin-expense-group').value,
      payer_user_id:proxyActive?$('fin-payer-user').value:'',on_behalf:proxyActive,application_id:$('finance-edit-id').value,version:$('finance-version').value,
      ...(window.FinanceInvoices?.draft?window.FinanceInvoices.draft():{invoice_fields:Object.fromEntries(['number','code','date','total','check_code'].map(key=>[key,$('fin-inv-'+key.replace('_','-')).value]))})};
  }
  async function restoreDraft(fields, files) {
    await load();
    let item=null;
    if(fields.application_id){
      const data=await request(`/api/finance/applications/${encodeURIComponent(fields.application_id)}/history`);item=data.item;
      if(!item||!['pending','rejected'].includes(item.status)||String(item.version)!==fields.version)throw new Error(t('申请已变化，请重新查看申请后编辑；草稿仍保留'));
    }
    if(fields.on_behalf&&!admin)throw new Error(t('需要管理员权限'));
    await openApplication(item,fields.on_behalf,fields.application_type);
    if(fields.application_type==='no_invoice')$('finance-amount').value=fields.amount||'';
    if(fields.on_behalf){
      const payer=payers.find(user=>user.id===fields.payer_user_id);
      if(fields.payer_user_id&&!payer){$('finance-dialog').close();throw new Error(t('付款人已不存在，请重新选择'));}
      $('fin-payer-user').value=fields.payer_user_id;applicationGroups(payer?.groups||[]);
    }
    $('finance-project').value=fields.project;$('finance-note').value=fields.application_note;
    if([...$('fin-expense-group').options].some(option=>option.value===fields.expense_group_id))$('fin-expense-group').value=fields.expense_group_id;
    if(window.FinanceInvoices?.restoreDraft){window.FinanceInvoices.restoreDraft(fields,files);return;}
    for(const [kind,file] of Object.entries(files)){
      $('fin-'+kind+'-name').textContent=file.name;$('fin-'+kind+'-name').title=file.name;
      $('fin-'+kind+'-prompt').textContent=t(kind==='invoice'?'保留现有发票 / 替换':'保留现有支付记录 / 替换');
    }
    $('finance-invoice').required=!files.invoice&&!item;
    window.FinanceInvoices?.fill({...item,invoice:{fields:fields.invoice_fields},files:[...(item?.files||[]),...Object.entries(files).map(([kind,file])=>({kind,size:file.size}))]});
  }
  async function openNoticeForm(item=null) {
    if(!admin)return;
    try {
      window.FinanceAnnouncementEditor ||= window.SharedAnnouncementEditor.create({scope:'finance',container:$('view-finance'),
        save:(value,editing)=>request('/api/admin/finance/announcements'+(editing?`/${encodeURIComponent(editing.id)}`:''),json(editing?'PUT':'POST',value)),saved:load});
      await window.FinanceAnnouncementEditor.open(item);
    }catch(e){error('finance-status',e.message);}
  }
  function cancelDetail(){detailAbort?.abort();detailAbort=null;detailSequence++;detailItem=detailEvent=null;$('fin-detail-dialog').classList.remove('fin-application-detail');$('fin-detail-actions').replaceChildren();$('fin-detail-actions').hidden=true;window.FinancePreviews?.reset();}
  $('fin-detail-dialog').addEventListener('close',()=>{cancelDetail();$('fin-detail-content').replaceChildren();window.scrollTo({top:detailScroll,behavior:'instant'});});
  const noteLinks=(item,event)=>item.files?.some(file=>file.kind==='note')?fileLink(item,'note',event):'';
  function applicationNote(note) {return note?`<div class="fin-application-note"><span class="fin-secondary">${t('申请备注')}</span><p class="fin-prewrap" data-i18n-skip>${html(note)}</p></div>`:'';}
  async function detail(appId) {
    cancelDetail();const abort=new AbortController(),seq=detailSequence;detailAbort=abort;
    $('fin-detail-dialog').classList.add('fin-application-detail');$('fin-detail-title').textContent=t('申请详情与历史');$('fin-detail-content').innerHTML=`<p role="status">${t('加载中…')}</p>`;show('fin-detail-dialog');
    try{
      const data=await request(`/api/finance/applications/${encodeURIComponent(appId)}/history`,{signal:abort.signal});
      if(abort.signal.aborted||seq!==detailSequence||!$('fin-detail-dialog').open)return;
      const item=data.item||all.find(item=>item.id===appId)||mine.find(item=>item.id===appId)||data.items[0]?.snapshot;
      const currentEvent=data.items.find(event=>event.version===item?.version);
      const summary=item?`<section class="fin-detail-summary"><h4 data-i18n-skip>${html(item.project)}</h4><dl>${[['申请编号',item.id],['付款人',identity(item)],['费用归属',item.expense_group_name],['金额',currency(cents(item))],['状态',t(names[item.status])],['提交时间',date(item.created_at)]].map(([label,value])=>`<div><dt>${t(label)}</dt><dd data-i18n-skip>${label==='付款人'?payer(item):html(value)}</dd></div>`).join('')}</dl>${applicationNote(item.application_note)}<div class="actions">${fileLink(item,'invoice',currentEvent)} ${item.application_type==='no_invoice'||item.files?.some(file=>file.kind==='payment')?fileLink(item,'payment',currentEvent):`<span class="fin-secondary">${t('未上传支付记录')}</span>`} ${noteLinks(item,currentEvent)}</div></section>`:'';
      const events=data.items.map(event=>`<article class="fin-event"><strong>${event.supersedes_event_id ? ui('再审核')+' · '+ui(names[event.previous_status])+' → ' : ''}${ui(names[event.action] || event.action)} · v${event.version}</strong><small class="muted"> ${html(date(event.created_at))}</small><p data-i18n-skip>${html(event.actor_name)} · ${html(event.snapshot.project)} · ${html(money(cents(event.snapshot)))} · ${html(event.snapshot.expense_group_name)}</p>${event.note?`<p data-i18n-skip>${html(event.note)}</p>`:''}${applicationNote(event.snapshot.application_note)}<div class="actions">${fileLink(event.snapshot,'invoice',event)} ${fileLink(event.snapshot,'payment',event)} ${noteLinks(event.snapshot,event)}</div></article>`).join('');
      $('fin-detail-content').innerHTML=`<div class="fin-detail-information">${summary}${window.FinanceInvoices?.breakdown?.(item)||''}<section class="fin-detail-history"><h4>${t('操作历史')}</h4>${events}</section></div><section id="fin-detail-previews" aria-label="${t('申请附件')}"></section>`;
      if(admin&&!window.SitePreview?.readOnly&&item?.payer_user_id){
        const profile=document.createElement('details');profile.className='fin-payer-profile';
        profile.innerHTML=`<summary>${t('付款人财务个人信息')}</summary><p class="fin-secondary">${t('显示付款人当前保存的信息；身份复核对本次会话有效 10 分钟。')}</p><div role="status"></div>`;
        $('fin-detail-content').querySelector('.fin-detail-summary').append(profile);
        let profileAbort;
        profile.addEventListener('toggle',async()=>{
          profileAbort?.abort();const content=profile.querySelector('div');content.replaceChildren();
          if(!profile.open)return;
          profileAbort=new AbortController();const current=profileAbort;
          abort.signal.addEventListener('abort',()=>current.abort(),{once:true});
          content.textContent=t('加载中…');
          try{
            const url=`/api/admin/finance/users/${encodeURIComponent(item.payer_user_id)}/profile`;
            let data;
            try { data=await request(url,{...json('POST',{}),signal:current.signal}); }
            catch(error) {
              if(error.code!=='finance_reauth_required')throw error;
              const verified=window.SiteSecurity.confirmIdentity
                ? await window.SiteSecurity.confirmIdentity('finance','查看付款人完整资料需要确认身份，验证后 10 分钟内无需重复验证。',{signal:current.signal})
                : await window.SiteSecurity.confirmPassword('查看付款人完整资料需要确认密码，验证后 10 分钟内无需重复输入。',{signal:current.signal}).then(password=>password===null?null:{current_password:password});
              if(verified===null||current.signal.aborted||!profile.open||seq!==detailSequence){if(!current.signal.aborted)content.textContent=t('已取消验证，可收起后重新展开。');return;}
              data=await request(url,{...json('POST',verified),signal:current.signal});
            }
            if(current.signal.aborted||!profile.open||seq!==detailSequence)return;
            content.innerHTML=`<dl>${[['学号',data.finance.student_number],['银行卡号',data.finance.bank_card_number],['开户行',data.finance.bank_name]].map(([label,value])=>`<div><dt>${t(label)}</dt><dd data-i18n-skip>${html(value||t('未填写'))}</dd></div>`).join('')}</dl>`;
          }catch(error){if(!current.signal.aborted)content.textContent=t(error.message);}
        });
      }
      detailItem=item;detailEvent=data.items.find(event=>event.is_current_review&&event.version===item?.version&&event.action===item?.status);
      const actions=$('fin-detail-actions');
      if(admin&&item?.status==='pending')actions.innerHTML=`<button type="button" class="fin-reject" data-detail-review="rejected">${t('驳回')}</button><button type="button" class="primary" data-detail-review="approved">${t('通过')}</button>`;
      else if(admin&&detailEvent)actions.innerHTML=`<button type="button" class="primary" data-detail-re-review="${html(detailEvent.id)}">${t('再审核')}</button>`;
      actions.hidden=!actions.children.length;
      window.FinancePreviews?.render(item,currentEvent);
    }catch(error){if(!abort.signal.aborted&&seq===detailSequence)$('fin-detail-content').textContent=t(error.message);}
  }
  function openReview(item,status,eventId=null) {
    review={item,status,eventId};
    $('fin-review-form').reset();error('fin-review-error');
    $('fin-review-title').textContent=t(eventId?'再审核申请':status==='rejected'?'驳回申请':'通过申请');
    $('fin-review-summary').textContent=`${identity(item)} · ${item.project} · ${money(cents(item))} · v${item.version}${eventId?' · '+t(names[item.status]):''}`;
    $('fin-re-review-hint').hidden=$('fin-re-review-result-label').hidden=!eventId;
    $('fin-re-review-result').required=!!eventId;
    for(const option of $('fin-re-review-result').options)option.disabled=!!eventId && option.value===item.status;
    $('fin-review-note-label').textContent=t(eventId?'改审原因':'审核意见');
    $('fin-review-note').required=!!eventId || status==='rejected';
    $('fin-review-note').placeholder=t(eventId?'请填写改审原因':status==='rejected'?'请填写驳回原因':'审核备注（可选）');
    $('fin-review-submit').textContent=t(eventId?'确认改审':'确认');
    show('fin-review-dialog');
  }
  function noticeDetail(id) {
    const item=announcements.find(value=>value.id===id);if(!item)return;
    cancelDetail();
    $('fin-detail-title').textContent=t('财务公告');$('fin-detail-content').innerHTML=`<h3 data-i18n-skip>${html(item.title)}</h3><small class="muted">${html(date(item.updated_at))}</small><div class="fin-prewrap" data-notice-body data-i18n-skip>${html(item.body)}</div>${$('fin-notice-history-dialog').open?`<div class="actions"><button type="button" data-close-dialog="fin-detail-dialog">${t('返回历史公告')}</button></div>`:''}`;show('fin-detail-dialog');
    window.SharedAnnouncementEditor?.read(item,$('fin-detail-content').querySelector('[data-notice-body]'),$('fin-detail-dialog')).catch(e=>error('finance-status',e.message));
  }
  $('fin-notice-search').addEventListener('input',()=>{noticePage=1;renderNoticeHistory();});
  $('fin-admin-notice-search').addEventListener('input',()=>{adminNoticePage=1;renderAdminNotices();});
  let applyForOther=false;
  function applyMenu(open,choosePayer=admin) {
    $('fin-apply-options').hidden=!open;
    $('finance-open-form').setAttribute('aria-expanded',String(open));
    for(const id of ['fin-apply-self','fin-apply-other'])$(id).hidden=!choosePayer;
    for(const id of ['fin-apply-invoice','fin-apply-no-invoice'])$(id).hidden=choosePayer;
    if(open)$(choosePayer?'fin-apply-self':'fin-apply-invoice').focus();
  }
  function ownPayerLabel() {
    $('fin-apply-self').innerHTML=`<span data-ui-text>${t('本账户')}</span>${accountName?`<span data-i18n-skip>（${html(accountName)}）</span>`:''}<span data-ui-text>${t('为付款人')}</span>`;
  }
  $('finance-open-form').addEventListener('click',()=>{applyForOther=false;applyMenu($('fin-apply-options').hidden);});
  $('fin-apply-self').addEventListener('click',()=>{applyForOther=false;applyMenu(true,false);});
  $('fin-apply-other').addEventListener('click',()=>{applyForOther=true;applyMenu(true,false);});
  for(const [id,mode] of [['fin-apply-invoice','invoice'],['fin-apply-no-invoice','no_invoice']]){
    $(id).addEventListener('click',()=>{applyMenu(false);$('finance-open-form').focus();openApplication(null,applyForOther,mode);});
  }
  $('fin-apply-options').addEventListener('keydown',event=>{
    const buttons=[...$('fin-apply-options').querySelectorAll('button:not([hidden])')];
    if(event.key==='Escape'){event.preventDefault();applyMenu(false);$('finance-open-form').focus();}
    else if(['ArrowDown','ArrowUp','Home','End'].includes(event.key)){event.preventDefault();const index=buttons.indexOf(document.activeElement);buttons[event.key==='Home'?0:event.key==='End'?1:(index+(event.key==='ArrowDown'?1:-1)+2)%2].focus();}
    else if(event.key==='Tab')applyMenu(false);
  });
  document.addEventListener('click',event=>{if(!$('finance-open-form').parentElement.contains(event.target))applyMenu(false);});
  $('fin-payer-search').addEventListener('input',renderPayers);
  $('fin-payer-user').addEventListener('change',()=>{applicationGroups(payers.find(user=>user.id===$('fin-payer-user').value)?.groups||[]);});
  $('finance-dialog').addEventListener('close',()=>{if($('fin-no-invoice-confirm').open)$('fin-no-invoice-confirm').close();payerAbort?.abort();payerSequence++;proxyActive=false;payers=[];$('fin-payer-user').replaceChildren();$('fin-payer-search').value='';});
  $('fin-new-notice').addEventListener('click',()=>openNoticeForm());
  for(const kind of ['invoice','payment']) $(kind==='invoice'?'finance-invoice':'finance-payment').addEventListener('change',event=>{
    if(window.FinanceInvoices?.files)return;
    const name=event.target.files[0]?.name || '';
    $('fin-'+kind+'-name').textContent=name;
    $('fin-'+kind+'-name').title=name;
  });
  $('finance-tabs').addEventListener('click',event=>{const button=event.target.closest('[data-fin-tab]');if(button)selectTab(button.dataset.finTab);});
  $('finance-tabs').addEventListener('keydown', event => {
    const current = event.target.closest('[data-fin-tab]');
    if (!current || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const buttons = [...$('finance-tabs').querySelectorAll('[data-fin-tab]')];
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
      : (buttons.indexOf(current) + (event.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length;
    event.preventDefault();
    buttons.forEach((button, index) => { button.tabIndex = index === next ? 0 : -1; });
    buttons[next].focus();
  });
  $('fin-reset').addEventListener('click',()=>{selectTab(tab,true,false);saveFinancePreferences();});
  $('fin-refresh').addEventListener('click',()=>load().catch(e=>error('finance-status',e.message)));
  $('fin-period').addEventListener('change',()=>{period();page=1;render();saveFinancePreferences();});
  for(const id of ['fin-search','fin-min','fin-max']) $(id).addEventListener('input',()=>{page=1;render();if(id!=='fin-search')saveFinancePreferences();else preferenceEpoch++;});
  for(const id of ['fin-from','fin-to'])$(id).addEventListener('input',()=>{preferenceEpoch++;});
  for(const id of ['fin-status','fin-from','fin-to','fin-group','fin-user','fin-reviewer','fin-breakdown']) $(id).addEventListener('change',()=>{page=1;render();saveFinancePreferences();});
  $('view-finance').addEventListener('click',async event=>{
    const chart=event.target.closest('[data-fin-chart]');
    if(chart){$('fin-'+chart.dataset.finChart+'-details').open=true;return;}
    const button=event.target.closest('button');
    if(!button)return;
    try {
      if(button.dataset.finExport){await exportReport(button.dataset.finExport);return;}
      if(button.dataset.finPeriod){$('fin-period').value=button.dataset.finPeriod;period();page=1;render();saveFinancePreferences();}
      if(button.dataset.closeDialog)hide(button.dataset.closeDialog);
      if(button.hasAttribute('data-fin-reset-filters')) { $('fin-reset').click(); $('fin-search').focus(); }
      if(button.dataset.finPage){
        const direction=button.dataset.finPage;
        page+=Number(direction);render();
        const pager=$('fin-panel-'+tab).querySelector('.fin-pager');
        (pager?.querySelector(`[data-fin-page="${direction}"]:not(:disabled)`) || pager?.querySelector('button:not(:disabled)'))?.focus({preventScroll:true});
      }
      if(button.dataset.history)await detail(button.dataset.history);
      if(button.dataset.editFinance)openApplication(mine.find(item=>item.id===button.dataset.editFinance));
      if(button.dataset.cancelFinance){const item=mine.find(item=>item.id===button.dataset.cancelFinance);if(confirm(t('撤销这条待审核申请？'))){await request(`/api/finance/applications/${encodeURIComponent(item.id)}/cancel?version=${item.version}`,{method:'POST'});await load();}}
      if(button.dataset.review)openReview(all.find(item=>item.id===button.dataset.review),button.dataset.result);
      if(button.dataset.detailReview&&admin&&detailItem?.status==='pending')openReview(detailItem,button.dataset.detailReview);
      if(button.dataset.detailReReview&&admin&&detailEvent?.id===button.dataset.detailReReview)openReview(detailItem,'',detailEvent.id);
      if(button.dataset.reReview){const event=history.find(item=>item.id===button.dataset.reReview);const item=all.find(item=>item.id===event?.application_id);if(!event?.is_current_review || !item || item.version!==event.version || item.status!==event.action)throw new Error(t('申请或审批记录已变化，请刷新后再审核'));openReview(item,'',event.id);}
      if(button.dataset.readNotice)noticeDetail(button.dataset.readNotice);
      if(button.id==='fin-notice-history')openNoticeHistory();
      if(button.dataset.noticePage){noticePage+=Number(button.dataset.noticePage);renderNoticeHistory();}
      if(button.dataset.adminNoticePage){adminNoticePage+=Number(button.dataset.adminNoticePage);renderAdminNotices();}
      if(button.dataset.editNotice)openNoticeForm(announcements.find(item=>item.id===button.dataset.editNotice));
      if(button.dataset.pinNotice){const item=announcements.find(item=>item.id===button.dataset.pinNotice);await request(`/api/admin/finance/announcements/${item.id}`,json('PUT',{title:item.title,body:item.body,...(item.blocks?{blocks:item.blocks,doc_version:item.doc_version}:{}),revision:item.revision,pinned:!item.pinned}));await load();}
      if(button.dataset.deleteNotice && confirm(t('删除这条公告？'))){await request(`/api/admin/finance/announcements/${button.dataset.deleteNotice}`,{method:'DELETE'});await load();}
    }catch(e){error('finance-status',e.message);}
  });
  $('view-finance').addEventListener('keydown',event=>{
    const chart=event.target.closest('[data-fin-chart]');
    if(chart && ['Enter',' '].includes(event.key)){event.preventDefault();$('fin-'+chart.dataset.finChart+'-details').open=true;}
  });
  async function submit(buttonId,statusId,action) {
    const button=$(buttonId);if(button.disabled)return;button.disabled=true;error(statusId);
    try {await action();}catch(e){error(statusId,e.message);}finally{button.disabled=false;}
  }
  async function exportReport(format) {
    if(reportAbort)return;
    const abort=new AbortController();reportAbort=abort;
    document.querySelectorAll('[data-fin-export]').forEach(button=>{button.disabled=true;});$('fin-export-menu').open=false;error('finance-status','正在导出全部匹配记录…');
    const filters={q:$('fin-search').value.trim(),status:$('fin-status').value,from:$('fin-from').value,to:$('fin-to').value,
      min:$('fin-min').value,max:$('fin-max').value,group:tab==='mine'?'':$('fin-group').value,user:tab==='mine'?'':$('fin-user').value,
      reviewer:tab==='history'?$('fin-reviewer').value:'',timezone:Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'};
    try {
      const payload={report:tab==='stats'?'groups':tab==='history'?'history':'applications',format,scope:tab==='mine'?'mine':'all',filters};
      const response=await fetch('/api/finance/reports/export',{...json('POST',payload),signal:abort.signal});
      if(!response.ok){const data=await response.json();throw new Error(data.detail || t('报表导出失败'));}
      const blob=await response.blob();
      if(abort.signal.aborted || location.hash!=='#view-finance' || !$('view-finance').isConnected)return;
      const url=URL.createObjectURL(blob),link=document.createElement('a');link.href=url;link.download='finance-'+payload.report+'.'+format;document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
      error('finance-status','报表已导出');
    }catch(e){if(!abort.signal.aborted)error('finance-status',e.message);}
    finally{if(reportAbort===abort){reportAbort=null;document.querySelectorAll('[data-fin-export]').forEach(button=>{button.disabled=false;});}}
  }
  function cancelReport(){reportAbort?.abort();reportAbort=null;document.querySelectorAll('[data-fin-export]').forEach(button=>{button.disabled=false;});$('fin-export-menu').open=false;}
  window.addEventListener('pagehide',cancelReport);window.addEventListener('hashchange',()=>{if(location.hash!=='#view-finance'){cancelReport();applyMenu(false);if($('finance-dialog').open)hide('finance-dialog');if($('fin-detail-dialog').open)hide('fin-detail-dialog');if($('fin-notice-history-dialog').open)hide('fin-notice-history-dialog');}});
  document.addEventListener('click',event=>{if(!$('fin-export-menu').contains(event.target))$('fin-export-menu').open=false;});
  $('finance-form').addEventListener('submit',event=>{event.preventDefault();submit('finance-submit','fin-form-status',async()=>{
    if([...$('finance-project').value.trim()].length>20)throw new Error(t('报销项目最多 20 个字符。'));
    const form=new FormData(),id=$('finance-edit-id').value;
    if(proxyActive){const selected=$('fin-payer-user').value;if(!payers.some(user=>user.id===selected))throw new Error(t('请先选择付款人'));form.set('payer_user_id',selected);}
    for(const [key,field] of [['project','finance-project'],['expense_group_id','fin-expense-group'],['application_note','finance-note']])form.set(key,$(field).value);
    if(id)form.set('version',$('finance-version').value);
    const manual=!$('finance-amount').disabled;
    form.set('application_type',manual?'no_invoice':'invoice');
    if(manual){
      if(!$('finance-note').value.trim())throw new Error(t('请填写申请备注'));
      if(!window.FinanceInvoices?.noteIds().length&&!window.FinanceInvoices?.files('note').length)throw new Error(t('请在申请备注中上传至少一张聊天截图'));
      form.set('amount',$('finance-amount').value);
      const confirm=$('fin-no-invoice-confirm');
      const accepted=await new Promise(resolve=>{
        confirm.returnValue='';
        confirm.addEventListener('close',()=>resolve(confirm.returnValue==='ok'),{once:true});
        $('fin-no-invoice-ok').onclick=()=>confirm.close('ok');
        confirm.showModal();
      });
      if(!accepted||!$('finance-dialog').open)return;
    }else if(window.FinanceInvoices)form.set('invoice_fields',JSON.stringify(window.FinanceInvoices.getFields()));
    for(const [key,field,kind] of [['invoice','finance-invoice','invoice'],['payment_record','finance-payment','payment'],['note_images','finance-note-files','note']]){
      if(manual&&kind!=='note')continue;
      const files=window.FinanceInvoices?.files?window.FinanceInvoices.files(kind).map(entry=>entry.file):[window.FinanceDrafts?.file(kind)||$(field).files[0]].filter(Boolean);
      for(const file of files){if(file.size>10*1024*1024)throw new Error(t('单个报销文件不能超过 10 MB'));form.append(key,file);}
    }
    if(window.FinanceInvoices?.noteIds)form.set('note_ids',JSON.stringify(window.FinanceInvoices.noteIds()));
    if(!manual&&window.FinanceInvoices?.paymentIds)form.set('payment_ids',JSON.stringify(window.FinanceInvoices.paymentIds()));
    try {
      const draft=await window.FinanceDrafts?.beforeSubmit();if(draft){form.set('draft_id',draft.id);form.set('draft_revision',draft.revision);}
      await request((proxyActive?'/api/admin/finance/applications':'/api/finance/applications')+(id?`/${encodeURIComponent(id)}`:''),{method:id?'PUT':'POST',body:form});
      window.FinanceDrafts?.afterSubmit(true);$('finance-dialog').close();await load();error('finance-status',id?'申请已更新。':'申请已提交。');
    } finally {window.FinanceDrafts?.afterSubmit();}
  });});
  $('fin-review-form').addEventListener('submit',event=>{event.preventDefault();submit('fin-review-submit','fin-review-error',async()=>{
    const reviewing=review,status=reviewing.eventId ? $('fin-re-review-result').value : reviewing.status;
    if(reviewing.eventId && !status)throw new Error(t('请选择新的审核结果'));
    if((reviewing.eventId || status==='rejected') && !$('fin-review-note').value.trim())throw new Error(t(reviewing.eventId?'请填写改审原因':'请填写驳回原因'));
    const payload={status,note:$('fin-review-note').value,version:reviewing.item.version};
    if(reviewing.eventId)payload.event_id=reviewing.eventId;
    await request(`/api/admin/finance/applications/${encodeURIComponent(reviewing.item.id)}/${reviewing.eventId?'re-review':'review'}`,json('POST',payload));
    if(review===reviewing)hide('fin-review-dialog');await load();
    if($('fin-detail-dialog').open&&detailItem?.id===reviewing.item.id)await detail(reviewing.item.id);
    if(reviewing.eventId)error('finance-status','再审核已保存，原审批记录已保留。');
  });});
  $('fin-history-rows').addEventListener('change',event=>{const id=event.target.dataset.selectEvent;if(id){event.target.checked?selected.add(id):selected.delete(id);render();}});
  $('fin-select-all').addEventListener('change',event=>{selected=new Set(event.target.checked?filtered().filter(item=>item.event.action==='approved' && item.event.is_current_review).map(item=>item.event.id):[]);render();});
  $('finance-batch-download').addEventListener('click',()=>submit('finance-batch-download','finance-status',async()=>{
    if(!selected.size)return;
    const response=await fetch('/api/admin/finance/download.zip',json('POST',{event_ids:[...selected]}));
    if(!response.ok){const data=await response.json();throw new Error(data.detail || t('批量下载失败'));}
    const url=URL.createObjectURL(await response.blob()),link=document.createElement('a');link.href=url;link.download='approved-finance.zip';document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }));
  document.addEventListener('site:language',()=>{ownPayerLabel();renderNotices();render();});
  document.addEventListener('finance:changed',()=>load().catch(e=>error('finance-status',e.message)));
  document.addEventListener('finance:open-application',event=>{if(location.hash==='#view-finance'&&typeof event.detail?.id==='string')load().then(()=>detail(event.detail.id)).catch(e=>error('finance-status',e.message));});
  return {load,start(value,username=''){admin=value;accountName=username;ownPayerLabel();applyMenu(false);$('finance-open-form').setAttribute('aria-haspopup','menu');if(!admin&&proxyActive&&$('finance-dialog').open)hide('finance-dialog');window.FinanceInvoices?.start(value);$('finance-admin').classList.toggle('hidden',!admin);$('finance-tabs').classList.toggle('hidden',!admin);$('fin-new-notice').classList.toggle('hidden',!admin);selectTab(admin?'review':'mine');window.FinanceDrafts?.start({read:draftFields,restore:restoreDraft});}};
})();
