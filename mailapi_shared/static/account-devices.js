(() => {
  const node = id => document.getElementById(id);
  const root = node('devices');
  if (!root || document.documentElement.dataset.accountSecurity !== 'enabled' || document.documentElement.dataset.userPreviewId || window.SitePreview?.readOnly) return;
  const identity = window.SiteSecurity, abort = new AbortController();
  const list = node('device-list'), others = node('device-revoke-others'), reload = node('device-refresh');
  const url = '/api/auth/security/sessions';
  let revoking = false;
  function status(message, error = false) {
    node('device-status').textContent = message;
    node('device-status').dataset.error = String(error);
  }
  function lock(value) {
    reload.disabled = value;
    others.disabled = value || list.children.length < 2;
    list.querySelectorAll('button').forEach(button => { button.disabled = value; });
  }
  function render(item) {
    const row = document.createElement('li');
    const details = document.createElement('div');
    const name = document.createElement('strong'), time = document.createElement('span');
    name.textContent = '浏览器登录';
    time.className = 'account-profile-hint';
    time.textContent = item.created_at ? '登录于 ' + new Date(item.created_at * 1000).toLocaleString('zh-CN', {hour12:false}) : '登录时间未知';
    details.append(name, time);
    row.append(details);
    if (item.current) {
      const badge = document.createElement('span');
      badge.className = 'account-security-tag'; badge.textContent = '当前登录';
      row.append(badge);
    }
    return row;
  }
  async function refresh(message = '') {
    if (reload.disabled && !revoking) return;
    list.replaceChildren();
    lock(true); status('正在读取登录设备…');
    try {
      const data = await identity.api(url, undefined, abort.signal);
      list.replaceChildren(...data.items.map(render));
      status(message || (data.items.length === 1 ? '仅当前浏览器已登录。' : ''));
    } catch (error) { if (!abort.signal.aborted) status(error.message, true); }
    finally { lock(false); }
  }
  async function revoke(target, message) {
    if (revoking) return;
    revoking = true; lock(true); status('');
    try {
      const proof = await identity.confirmIdentity('sessions.revoke', message, {target, signal:abort.signal});
      if (!proof) return;
      const result = await identity.api(url + '/revoke', {...proof, target}, abort.signal);
      await refresh('已退出 ' + result.revoked + ' 个登录，当前登录已保留。');
    } catch (error) { if (!abort.signal.aborted) status(error.message, true); }
    finally { revoking = false; lock(false); }
  }
  others.addEventListener('click', () => revoke('others', '确认退出其他所有登录？当前浏览器将保留登录状态。'));
  reload.addEventListener('click', () => refresh());
  window.addEventListener('pagehide', () => abort.abort());
  window.AccountDevices = {refresh, revoking:() => revoking};
  if (!root.hidden) { const ready = refresh(); window.WorkspacePage?.waitUntil(ready); }
})();
