function subscriptionExpiry(expiresAt, expiresOn, now = new Date()) {
  const automatic = Number.isFinite(expiresAt);
  const end = new Date(automatic ? expiresAt * 1000 : `${expiresOn}T00:00:00`);
  if (!Number.isFinite(end.getTime())) return null;
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  const days = automatic ? Math.ceil((end.getTime() - now.getTime()) / 86400000)
    : Math.round((Date.parse(expiresOn + 'T00:00:00Z') - today) / 86400000);
  const date = automatic ? [String(end.getFullYear()).slice(-2), String(end.getMonth() + 1).padStart(2, '0'), String(end.getDate()).padStart(2, '0')].join('.')
    : expiresOn.slice(2).replaceAll('-', '.');
  return { end, date, remaining: days <= 0 ? '已到期' : `${days} Day left`, due: days <= 5 };
}

function renderAccountSubscription(item, escapeHtml, now = new Date()) {
  const start = item.subscription_started_on;
  const manualEnd = item.subscription_expires_on || item.subscription_ends_on;
  const accounts = (item.codex || []).filter(account => account.subscription?.source === 'id_token');
  const snapshots = accounts.map(account => account.subscription);
  const automaticAccount = accounts.find(account => account.subscription.available === true
    && Number.isFinite(account.subscription.expires_at));
  const automatic = automaticAccount?.subscription;
  const latest = snapshots.reduce((found, value) => (value.checked_at || 0) > (found?.checked_at || 0) ? value : found, null);
  const inspected = automatic || latest || snapshots[0];
  const checked = inspected?.checked_at;
  const checkedText = checked ? new Date(checked * 1000).toLocaleString('zh-CN', { hour12: false }) : '无记录';
  const manual = Boolean(manualEnd);
  let note = '';
  if (!automatic && snapshots.length) {
    const reasons = {
      missing_dates: '授权日期缺失', invalid_dates: '授权日期无效', account_mismatch: '授权账户不匹配',
    };
    const reason = inspected?.unavailable_reason;
    note = `；${reasons[reason] || '授权日期不可用'}，${manual ? '已回退手填' : '请管理员补充'}`;
  }
  let metadata = `<div class="subscription-meta">授权上次核对：${escapeHtml(checkedText + note)}</div>`;
  const lines = [];
  if (automatic) {
    const expiry = subscriptionExpiry(automatic.expires_at, null, now);
    const login = String(item.login || item.email || '').trim().toLowerCase();
    const linked = String(automaticAccount.email || '').trim().toLowerCase();
    const history = automaticAccount.reauth_required || Boolean(login && linked && login !== linked);
    const source = `授权文件 ID Token（到期日）${history ? ' · 历史记录，待核对' : ''}`;
    const remaining = history && expiry.remaining === '已到期' ? '原记录已到期' : expiry.remaining;
    const title = `${source}：${expiry.end.toLocaleString()}；上次核对：${checkedText}`;
    lines.push(`<div class="subscription-expiry${history ? ' subscription-history' : expiry.due ? ' subscription-due' : ''}" title="${escapeHtml(title)}">${history ? '授权记录到期' : '订阅到期'}：${escapeHtml(expiry.date)} (${remaining})<span class="subscription-origin">${history ? '授权文件 · 历史记录' : '授权文件'}</span></div>`);
    metadata = `<div class="subscription-source">${escapeHtml(source)}；此日期来自授权记录，不代表实时订阅查验。</div>${metadata}`;
  }
  const manualExpiry = subscriptionExpiry(undefined, manualEnd, now);
  if (manualExpiry) {
    const direct = Boolean(item.subscription_expires_on);
    const displayDate = direct ? manualExpiry.date : start.slice(2).replaceAll('-', '.');
    const source = direct ? '手填到期日' : '手填开通日';
    const label = `${automatic ? '手填' : ''}${direct ? '订阅到期' : '订阅开通'}`;
    lines.push(`<div class="subscription-expiry${manualExpiry.due ? ' subscription-due' : ''}" title="${escapeHtml(`${source}计算到期：${manualEnd}`)}">${label}：${escapeHtml(displayDate)} (${manualExpiry.remaining})<span class="subscription-origin">${source}</span></div>`);
    metadata += `<div class="subscription-source">${source}计算到期：${escapeHtml(manualEnd)}</div>`;
  }
  if (!lines.length) lines.push('<div class="muted" data-ui-text>订阅到期：未设置</div>');
  return `<div class="subscription-time">${lines.join('')}<details class="subscription-details"><summary>日期详情</summary>${metadata}</details></div>`;
}
