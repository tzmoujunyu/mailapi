(() => {
  const node = id => document.getElementById(id);
  const escape = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[char]));
  let groups = [], accounts = [], mailboxes = [], selected = '', generation = 0;
  let busy = false, readOnly = false, editing = null, authTarget = null, mailTarget = null;
  const preview = new URLSearchParams(location.search);
  const scopeQuery = preview.get('preview') === '1' ? `?${new URLSearchParams({preview:'1', user_id:preview.get('user_id') || ''})}` : '';
  const path = (suffix = '', group = selected) => `/api/group-gpt/${encodeURIComponent(group)}${suffix}`;
  async function api(url, options = {}) {
    const response = await fetch(url + scopeQuery, {cache:'no-store', ...options,
      headers:{'Content-Type':'application/json', ...options.headers}});
    if (!response.ok) {
      const error = new Error((await response.json().catch(() => ({}))).detail || '操作失败，请重试');
      error.status = response.status;
      throw error;
    }
    return response.json();
  }
  const write = (url, method, payload) => api(url, {method, body:JSON.stringify(payload)});
  function message(text, bad = false, target = 'group-message') {
    node(target).textContent = text;
    node(target).classList.toggle('error', bad);
  }
  function controls() {
    node('group-select').disabled = busy || !groups.length;
    for (const id of ['group-add-gpt','group-add-gmail','group-add-outlook']) node(id).disabled = busy || !selected || readOnly;
    document.querySelectorAll('dialog button, dialog input, dialog textarea, dialog select, [data-action]').forEach(button => {
      button.disabled = busy || (readOnly && (button.dataset.write === 'true' || button.type === 'submit'));
    });
  }
  async function perform(task, errorTarget = 'group-message') {
    if (busy) return;
    busy = true; controls(); message('', false, errorTarget);
    try { await task(); }
    catch (error) {
      if ([401,403,404].includes(error.status)) { clearResources(); await loadGroups(false).catch(() => {}); }
      message(error.message, true, errorTarget);
    } finally { busy = false; controls(); }
  }
  function clearResources() {
    generation++; accounts = []; mailboxes = []; editing = authTarget = mailTarget = null;
    document.querySelectorAll('dialog').forEach(dialog => { if (dialog.open) dialog.close(); });
    render();
  }
  async function loadGroups(load = true) {
    const data = await api('/api/group-gpt/groups');
    groups = data.items; readOnly = Boolean(data.read_only);
    const next = groups.some(item => item.id === selected) ? selected : (groups[0]?.id || '');
    if (next !== selected) clearResources();
    selected = next;
    node('group-select').innerHTML = groups.length
      ? groups.map(group => `<option value="${escape(group.id)}">${escape(group.name)}</option>`).join('')
      : '<option value="">暂未加入小组</option>';
    node('group-select').value = selected;
    node('group-scope').textContent = readOnly ? '用户预览：仅查看' : data.can_manage_all ? 'admin：可管理所有小组；全站公共池在全站控制台配置' : '当前小组成员共同维护，仅在本组共享';
    controls();
    if (!selected) message('暂未加入小组，请联系管理员分配小组。');
    else if (load) await loadGroup();
  }
  async function loadGroup() {
    if (!selected) return;
    const current = selected, version = ++generation;
    try {
      const [gpt, mail] = await Promise.all([api(path('/accounts', current)), api(path('/mailboxes', current))]);
      if (selected !== current || generation !== version) return;
      accounts = gpt.items; mailboxes = mail.items; render();
    } catch (error) {
      if (selected !== current || generation !== version) return;
      clearResources();
      if ([401,403,404].includes(error.status)) await loadGroups(false).catch(() => {});
      throw error;
    }
  }
  const action = (name, label, key, extra = '', write = false) => `<button type="button" data-action="${name}" data-key="${escape(key)}" ${extra} data-write="${write}">${label}</button>`;
  function render() {
    node('gpt-count').textContent = accounts.length;
    node('mail-count').textContent = mailboxes.length;
    const search = node('group-gpt-search').value.trim().toLowerCase();
    const items = accounts.filter(item => `${item.login} ${(item.codex || []).map(row => row.email).join(' ')}`.toLowerCase().includes(search));
    node('group-gpt-rows').innerHTML = items.map(item => {
      const automatic = (item.codex || []).find(row => row.subscription?.available)?.subscription;
      const expiry = automatic?.expires_at ? new Date(automatic.expires_at * 1000).toLocaleDateString() : (item.subscription_expires_on || item.subscription_ends_on || '未设置');
      const names = item.mailbox_ids.map(id => mailboxes.find(mail => mail.name === id)?.email).filter(Boolean);
      return `<tr><td><strong>${escape(item.login)}</strong><small>${escape(names.join('、'))}</small></td><td>${escape(expiry)}</td><td>${item.codex.length ? item.codex.map(row => `<span class="badge">${escape(row.chatgpt_plan_type || 'Codex')}</span>`).join('') : '<span class="muted">未配置</span>'}</td><td><div class="actions">${action('copy-login','复制账号',item.key)}${item.has_gpt_password ? action('password','复制密码',item.key) : ''}${item.has_totp_secret ? action('totp-code','复制 2FA 验证码',item.key) : ''}${action('edit','编辑',item.key,'',true)}${action('auth','Codex 授权',item.key)}${action('history','修改记录',item.key)}${action('delete','删除',item.key,'class="danger"',true)}</div></td></tr>`;
    }).join('') || '<tr><td colspan="4" class="muted">本组暂无匹配的 GPT 账号</td></tr>';
    const mailSearch = node('group-mail-search').value.trim().toLowerCase();
    node('group-mail-rows').innerHTML = mailboxes.filter(item => `${item.email} ${item.note}`.toLowerCase().includes(mailSearch)).map(item => `<tr><td><strong>${escape(item.email)}</strong><small>${escape(item.provider)}${item.note ? ' · '+escape(item.note) : ''}</small></td><td>${escape(item.enabled ? item.status || '等待监听' : '已停用')}<small>${item.authorized ? '已保存授权' : '待授权'}</small></td><td><span class="code">${escape(item.result_value || item.last_code || '—')}</span><small>${escape(item.rule_name || '')}</small></td><td><div class="actions">${action('mail-history','接码记录',item.name)}${action('mail-edit','设置',item.name,'',true)}${action('mail-reauth','重新授权',item.name,'',true)}${action('mail-delete','移除',item.name,'class="danger"',true)}</div></td></tr>`).join('') || '<tr><td colspan="4" class="muted">本组暂无匹配的邮箱</td></tr>';
    controls();
  }
  function openAccount(account = null) {
    editing = account;
    node('group-account-form').reset();
    node('group-account-title').textContent = account ? '编辑本组 GPT 账号' : '添加 GPT 账号';
    node('group-account-login').value = account?.login || '';
    node('group-account-expiry').value = account?.subscription_expires_on || account?.subscription_ends_on || '';
    node('group-credential-clear').innerHTML = account
      ? `${account.has_gpt_password ? action('clear-password','清除已存密码',account.key,'class="danger"',true) : ''}${account.has_totp_secret ? action('clear-secret','清除已存 2FA 密钥',account.key,'class="danger"',true) : ''}` : '';
    node('group-account-mailboxes').innerHTML = mailboxes.map(mail => `<label><input type="checkbox" value="${escape(mail.name)}" ${account?.mailbox_ids.includes(mail.name) ? 'checked' : ''}>${escape(mail.email)}</label>`).join('') || '<span class="muted">请先在邮箱池添加本组邮箱</span>';
    message('', false, 'group-account-error'); node('group-account-dialog').showModal();
  }
  function showAuth(account) {
    authTarget = account;
    node('group-auth-account').textContent = account.login;
    node('group-auth-records').innerHTML = account.codex.map(record => `<div class="workspace-record"><strong>${escape(record.email)}</strong><small class="muted"> ${escape(record.workspace_id || record.id)}</small><p>${escape(record.status || '已导入')}${record.usage?.used_percent != null ? ` · 已用 ${escape(record.usage.used_percent)}%` : ''}</p><div class="actions">${action('auth-download','下载授权',record.id)}${action('auth-refresh','刷新额度',record.id,'',true)}${action('auth-remove','移除授权',record.id,'class="danger"',true)}</div></div>`).join('') || '<p class="muted">尚未上传 Codex 授权</p>';
    message('', false, 'group-auth-error');
    if (!node('group-auth-dialog').open) node('group-auth-dialog').showModal();
    controls();
  }
  async function beginMail(provider, accountName = null) {
    node('group-mail-callback-form').reset(); node('group-mail-auth-link').hidden = true;
    message('正在准备授权链接…', false, 'group-mail-auth-status');
    node('group-mail-auth-dialog').showModal();
    await perform(async () => {
      const data = await write(path('/mailboxes/auth/start'), 'POST', {provider, account_name:accountName});
      node('group-mail-auth-link').href = data.auth_url; node('group-mail-auth-link').hidden = false;
      message('点击下方链接，登录要共享给本组的邮箱。', false, 'group-mail-auth-status');
    }, 'group-mail-auth-error');
  }
  node('group-account-form').addEventListener('submit', event => {
    event.preventDefault();
    perform(async () => {
      const payload = {login:node('group-account-login').value,
        subscription_expires_on:node('group-account-expiry').value,
        mailbox_ids:[...node('group-account-mailboxes').querySelectorAll('input:checked')].map(input => input.value)};
      for (const field of ['password','secret']) if (node(`group-account-${field}`).value) payload[field] = node(`group-account-${field}`).value;
      if (editing) payload.revision = editing.revision;
      await write(path(`/accounts${editing ? '/'+encodeURIComponent(editing.key) : ''}`), editing ? 'PUT' : 'POST', payload);
      node('group-account-dialog').close(); await loadGroup(); message('账号已保存，仅在当前小组共享。');
    }, 'group-account-error');
  });
  node('group-auth-form').addEventListener('submit', event => {
    event.preventDefault();
    perform(async () => {
      const file = node('group-auth-file').files[0];
      if (!file || file.size > 60000) throw new Error('请选择小于 60 KB 的完整 auth.json');
      const key = authTarget.key;
      await write(path(`/accounts/${encodeURIComponent(key)}/codex-auth`), 'PUT', {revision:authTarget.revision, auth_json:await file.text()});
      node('group-auth-form').reset(); await loadGroup(); showAuth(accounts.find(item => item.key === key));
      message('本组授权已保存。', false, 'group-auth-error');
    }, 'group-auth-error');
  });
  node('group-mail-callback-form').addEventListener('submit', event => {
    event.preventDefault();
    perform(async () => {
      await write(path('/mailboxes/auth/complete'), 'POST', {callback_url:node('group-mail-callback').value});
      node('group-mail-auth-dialog').close(); await loadGroup(); message('本组邮箱授权已完成。');
    }, 'group-mail-auth-error');
  });
  node('group-mail-edit-form').addEventListener('submit', event => {
    event.preventDefault();
    perform(async () => {
      await write(path(`/mailboxes/${encodeURIComponent(mailTarget.name)}`), 'PUT', {note:node('group-mail-note').value, enabled:node('group-mail-enabled').checked});
      node('group-mail-edit-dialog').close(); await loadGroup(); message('本组邮箱设置已保存。');
    }, 'group-mail-edit-error');
  });
  document.addEventListener('click', event => {
    const close = event.target.closest('[data-close]');
    if (close && !busy) { node(close.dataset.close).close(); return; }
    const button = event.target.closest('[data-action]');
    if (!button || busy) return;
    const name = button.dataset.action, key = button.dataset.key;
    const account = accounts.find(item => item.key === key);
    if (name === 'edit') { openAccount(account); return; }
    if (name === 'auth') { showAuth(account); return; }
    if (name === 'mail-reauth') { const mail = mailboxes.find(item => item.name === key); beginMail(mail.provider, key); return; }
    if (name === 'mail-edit') {
      mailTarget = mailboxes.find(item => item.name === key);
      node('group-mail-edit-address').textContent = mailTarget.email;
      node('group-mail-note').value = mailTarget.note || ''; node('group-mail-enabled').checked = mailTarget.enabled;
      message('', false, 'group-mail-edit-error'); node('group-mail-edit-dialog').showModal(); return;
    }
    perform(async () => {
      const accountPath = account ? path(`/accounts/${encodeURIComponent(key)}`) : '';
      if (name === 'copy-login') { await navigator.clipboard.writeText(account.login); message('账号已复制。'); }
      else if (['password','totp-code'].includes(name)) {
        const data = await api(`${accountPath}/credentials/${name}`);
        await navigator.clipboard.writeText(data.value); message(name === 'password' ? '密码已复制。' : `2FA 验证码已复制，${Math.max(0,Math.floor(data.expires_at-Date.now()/1000))} 秒后失效。`);
      } else if (name === 'clear-password' || name === 'clear-secret') {
        if (!confirm('清除本组保存的这项登录信息？此操作只修改本组记录。')) return;
        await write(`${accountPath}/credentials/${name === 'clear-password' ? 'password' : 'secret'}`, 'DELETE', {revision:account.revision});
        node('group-account-dialog').close(); await loadGroup(); message('本组保存的登录信息已清除。');
      } else if (name === 'delete') {
        if (!confirm(`删除本组账号 ${account.login}？将一并移除本组保存的登录信息和 Codex 授权。`)) return;
        await write(accountPath, 'DELETE', {revision:account.revision}); await loadGroup(); message('本组账号已删除。');
      } else if (name === 'history' || name === 'mail-history') {
        const data = await api(name === 'history' ? `${accountPath}/history` : path(`/mailboxes/${encodeURIComponent(key)}/history`));
        node('group-history-title').textContent = name === 'history' ? '本组账号修改记录' : '本组邮箱接码记录';
        node('group-history-content').textContent = data.items.length ? data.items.map(item => name === 'history' ? `${item.created_at || item.at || ''} · ${item.actor || ''}\n${(item.descriptions || []).join('\n')}` : `${item.created_at || ''}\n${item.result_value || item.code || item.value || ''}\n${item.subject || ''}`).join('\n\n') : '暂无记录';
        node('group-history-dialog').showModal();
      } else if (name === 'mail-delete') {
        if (!confirm('移除此邮箱？将停止监听并解除本组 GPT 账号的邮箱关联。')) return;
        await write(path(`/mailboxes/${encodeURIComponent(key)}`), 'DELETE', {}); await loadGroup(); message('本组邮箱已移除。');
      } else if (name.startsWith('auth-')) {
        const target = authTarget, url = path(`/accounts/${encodeURIComponent(target.key)}/codex/${encodeURIComponent(key)}`);
        if (name === 'auth-download') {
          const data = await api(`${url}/auth`);
          const href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type:'application/json'}));
          const link = document.createElement('a'); link.href = href; link.download = 'auth.json'; link.click();
          setTimeout(() => URL.revokeObjectURL(href), 1000);
        } else {
          if (name === 'auth-remove' && !confirm('移除这个工作区在本组保存的授权？')) return;
          await write(url + (name === 'auth-refresh' ? '/quota' : ''), name === 'auth-refresh' ? 'POST' : 'DELETE', {revision:target.revision});
          await loadGroup(); showAuth(accounts.find(item => item.key === target.key));
        }
      }
    }, name.startsWith('auth-') ? 'group-auth-error' : 'group-message');
  });
  node('group-select').addEventListener('change', () => {
    if (busy) return;
    clearResources(); selected = node('group-select').value; message('');
    perform(loadGroup);
  });
  node('group-refresh').addEventListener('click', () => perform(loadGroups));
  node('group-add-gpt').addEventListener('click', () => openAccount());
  node('group-add-gmail').addEventListener('click', () => beginMail('gmail'));
  node('group-add-outlook').addEventListener('click', () => beginMail('outlook'));
  for (const id of ['group-gpt-search','group-mail-search']) node(id).addEventListener('input', render);
  for (const kind of ['gpt','mail']) node(`group-${kind}-tab`).addEventListener('click', () => {
    for (const panel of ['gpt','mail']) {
      node(`group-${panel}-panel`).hidden = panel !== kind;
      node(`group-${panel}-tab`).setAttribute('aria-selected', String(panel === kind));
    }
  });
  document.querySelectorAll('dialog').forEach(dialog => {
    dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
    dialog.addEventListener('close', () => {
      dialog.querySelectorAll('input[type="password"],input[type="file"],input[type="url"]').forEach(input => { input.value = ''; });
      if (dialog.id === 'group-mail-auth-dialog') { node('group-mail-auth-link').removeAttribute('href'); node('group-mail-auth-link').hidden = true; }
    });
  });
  setInterval(() => {
    if (selected && !busy && !document.hidden && !document.querySelector('dialog[open]')) perform(loadGroup);
  }, 15000);
  perform(loadGroups);
})();
