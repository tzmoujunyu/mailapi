function setupAccountCodexAuth(onSaved) {
  const node = id => document.getElementById(`account-codex-${id}`);
  const dialog = node('dialog');
  let target = null, generation = 0, saving = false;
  function message(text, bad = false) {
    node('message').textContent = text;
    node('message').className = bad ? 'account-codex-error' : 'muted';
  }
  function clearLink() {
    node('url').value = '';
    node('open').removeAttribute('href');
    node('open').hidden = true;
    node('copy').disabled = true;
  }
  function controls() {
    for (const id of ['close', 'retry', 'submit', 'upload', 'file', 'callback']) node(id).disabled = saving;
    node('copy').disabled = saving || !node('url').value;
    node('dialog').setAttribute('aria-busy', String(saving));
  }
  async function request(path, method, payload, timeout = 15000) {
    const response = await fetch(path, {method, cache: 'no-store', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload), signal: AbortSignal.timeout(timeout)});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || '操作失败，请稍后重试');
    return data;
  }
  async function start(restart = false) {
    if (!target || saving) return;
    const current = target, version = ++generation;
    clearLink(); node('callback').value = ''; node('retry').disabled = true;
    message('正在准备登录链接…');
    try {
      const data = await request(current.base + '/codex-oauth/start', 'POST', {revision: current.revision,
        ...(current.codexId ? {codex_id: current.codexId} : {}), ...(restart ? {restart: true} : {})});
      if (version !== generation) return;
      if (!/^https?:\/\//.test(data.auth_url || '')) throw new Error('未取得登录链接，请重试');
      node('url').value = data.auth_url;
      node('open').href = data.auth_url; node('open').hidden = false; node('copy').disabled = false;
      node('identity').textContent = data.target_email ? `请登录对应的 Codex 账号：${data.target_email}` : '首次授权将把登录后的 Codex 身份关联到当前 GPT 账号。';
      const seconds = Number.isFinite(data.expires_in) ? Math.max(0, Math.ceil(data.expires_in)) : 900;
      const remaining = seconds >= 60 ? `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒` : `${seconds} 秒`;
      message(`${data.resumed ? '已续用原授权链接。' : ''}链接剩余 ${remaining}。有效期内可关闭后重开同一账号，提交原返回链接；重新获取将作废旧链接。`);
    } catch (error) {
      if (version === generation) message(error.name === 'TimeoutError' ? '获取登录链接超时，请重新获取。' : error.message, true);
    } finally { if (version === generation) node('retry').disabled = false; }
  }
  async function save(task) {
    if (!target || saving || window.__USER_PREVIEW__) return;
    const current = target;
    saving = true; generation++; controls();
    message('正在核对账号并保存授权，请勿重复提交…');
    try {
      await task(current);
      saving = false; dialog.close();
      await onSaved();
    } catch (error) {
      message(error.name === 'TimeoutError' ? '提交等待超时，请先刷新账号确认结果，再重新获取链接。' : error.message, true);
    } finally { saving = false; controls(); }
  }
  node('retry').addEventListener('click', () => start(true));
  node('close').addEventListener('click', () => { if (!saving) dialog.close(); });
  dialog.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
  dialog.addEventListener('close', () => {
    generation++; target = null; clearLink(); node('callback').value = ''; node('file').value = '';
  });
  node('copy').addEventListener('click', async () => {
    try {
      if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(node('url').value);
      else { node('url').focus(); node('url').select(); if (!document.execCommand('copy')) throw new Error('copy failed'); }
      message('登录链接已复制。');
    } catch { node('url').focus(); node('url').select(); message('请复制上方选中的完整登录链接。'); }
  });
  node('web-form').addEventListener('submit', event => {
    event.preventDefault();
    const callback = node('callback').value.trim();
    if (!callback) { message('请粘贴完整返回链接。', true); return; }
    save(current => request(current.base + '/codex-oauth/complete', 'POST', {callback_url: callback}, 45000));
  });
  node('file-form').addEventListener('submit', event => {
    event.preventDefault();
    const file = node('file').files[0];
    if (!file || file.size > 60000) { message('请选择小于 60 KB 的完整 auth.json 文件。', true); return; }
    save(async current => request(current.base + '/codex-auth', 'PUT', {revision: current.revision, auth_json: await file.text()}, 45000));
  });
  return {
    open(account, codexId = '') {
      if (saving || window.__USER_PREVIEW__) return;
      const group = account.private_group_id;
      target = {revision: account.revision, codexId,
        base: group ? `/api/group-gpt/${encodeURIComponent(group)}/accounts/${encodeURIComponent(account.private_account_key || account.key)}`
          : `/api/accounts/gpt/${encodeURIComponent(account.key)}`};
      node('title').textContent = account.codex?.length ? '重新授权 Codex' : '授权 Codex';
      node('target').textContent = `${account.login || account.email} · ${account.private_group_name || '全站公共资源'}`;
      node('identity').textContent = '';
      node('callback').value = ''; node('file').value = ''; node('backup').open = false;
      controls();
      if (!dialog.open) dialog.showModal();
      start();
    },
  };
}
