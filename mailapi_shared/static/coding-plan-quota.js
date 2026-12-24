const codingPlanProviders = {
  zhipu: '智谱 GLM Coding Plan',
  kimi: 'Kimi Code',
  xiaomi: '小米 MiMo Token Plan',
};
const pendingCodingPlanQuotas = new Set();

function renderQuotaMeter(label, remaining, details, escapeHtml) {
  if (!Number.isFinite(remaining)) return '';
  const percent = Math.max(0, Math.min(100, remaining));
  const title = escapeHtml(label);
  const meterLabel = title.replace(/"/g, '&quot;');
  const notes = details.map(text => `<div class="muted">${escapeHtml(text)}</div>`).join('');
  return `<div data-ui-text class="quota-cell${percent === 0 ? ' quota-empty' : ''}">
    <div class="quota-head"><span class="quota-title">${title}</span><span class="quota-value">${percent}%</span></div>
    <div class="quota-track" role="meter" aria-label="${meterLabel}剩余比例" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><div class="quota-fill" style="width:${percent}%"></div></div>
    ${notes}
  </div>`;
}

function codexQuotaHistoryReason(item, now = Date.now() / 1000) {
  if (item.reauth_required) return '授权失效，重新授权并刷新后可确认当前额度';
  if (item.usage_error || item.error || item.refresh_error) return '最近查询失败，刷新后可确认当前额度';
  if (Number.isFinite(item.usage?.resets_at) && item.usage.resets_at <= now) return '该额度周期已结束，等待刷新确认';
  return '';
}

function renderCodexQuota(item, escapeHtml, formatTime) {
  const usage = item.usage;
  if (usage?.used_percent == null) return '<span class="muted" data-ui-text>未提供</span>';
  const reason = codexQuotaHistoryReason(item);
  const details = usage.resets_at ? [`${reason ? '原重置时间：' : '重置时间：'}${formatTime(usage.resets_at)}`] : [];
  const meter = renderQuotaMeter(reason ? '历史周额度' : '周额度', Math.round(100 - Number(usage.used_percent)), details, escapeHtml);
  if (!meter) return '<span class="muted" data-ui-text>未提供</span>';
  const captured = usage.captured_at ? formatTime(usage.captured_at) : '无记录';
  const updated = `<div class="muted quota-captured" data-ui-text>${reason ? '采集于' : '更新于'} ${escapeHtml(captured)}</div>`;
  if (!reason) return meter + updated;
  return `<div data-ui-text class="quota-history" role="note"><span class="quota-history-label">历史数据</span>${meter}${updated}<div class="muted">${escapeHtml(reason)}</div></div>`;
}

function renderCodingPlanQuota(item, escapeHtml, formatTime) {
  if (!item.provider) return '<span class="muted" data-ui-text>未设置平台</span>';

  const quota = item.quota || {};
  const windows = (quota.windows || []).map(window => {
    const timestamp = window.period_end_at || window.reset_at;
    const details = timestamp ? [`${formatTime(timestamp)} ${window.period_end_at ? '周期结束' : '重置'}`] : [];
    return renderQuotaMeter(window.label, window.remaining_percent, details, escapeHtml);
  }).join('');
  const updated = quota.updated_at ? `<div class="muted" data-ui-text>更新于 ${escapeHtml(formatTime(quota.updated_at))}</div>` : '';
  const error = quota.error ? `<div class="muted" role="status">${escapeHtml(quota.error)}</div>` : '';
  let status = '';
  if (!item.quota_query_enabled) {
    status = '<div class="muted">当前环境未启用外部额度查询</div>';
  } else if (quota.pending || (!windows && !error)) {
    status = '<div class="muted">正在查询额度…</div>';
  }
  return `<div class="quota-stack">${windows}${updated}${error}${status}</div>`;
}

function refreshVisibleCodingPlanQuotas(items, pathFor = path => path) {
  if (document.hidden) return;
  for (const item of items) {
    if (!item.quota_refresh_due || pendingCodingPlanQuotas.has(item.id)) continue;
    pendingCodingPlanQuotas.add(item.id);
    const path = `/api/coding-plans/${encodeURIComponent(item.id)}/quota`;
    fetch(pathFor(path), { method: 'POST', cache: 'no-store' })
      .catch(() => {})
      .finally(() => pendingCodingPlanQuotas.delete(item.id));
  }
}
