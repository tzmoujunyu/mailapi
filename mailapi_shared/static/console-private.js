(() => {
  const scope = document.getElementById('console-scope');
  if (scope?.dataset.mode !== 'private') return;
  const group = scope.dataset.groupId;
  document.querySelectorAll('[data-console-public] [data-search-scope]').forEach(element => element.removeAttribute('data-search-scope'));
  const node = id => document.getElementById(id);
  const gptLoginCheck = bindCodexLoginCheck('gpt');
  const gptCodexAuth = setupAccountCodexAuth(() => refresh(true));
  const escape = value => String(value ?? '').replace(/[&<>"']/g, character => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[character]));
  const path = suffix => `/api/group-gpt/${encodeURIComponent(group)}${suffix}`;
  const button = (action, label, key, extra = '') => `<button type="button" class="btn${['delete','mail-delete','auth-remove','clear-password','clear-secret'].includes(action) ? ' btn-danger' : ''}" data-private-action="${action}" data-key="${escape(key)}" ${extra}>${label}</button>`;
  let accounts = [], mailboxes = [], busy = false, denied = !group, generation = 0;
  let editing = null, credential = null, mailboxTarget = null, mailTarget = null, authTarget = null;
  const dialogs = [...document.querySelectorAll('dialog')];
  const message = (text, bad = false, id = 'gpt-message') => {
    node(id).textContent = text;
    node(id).classList.toggle('bad', bad);
  };
  function controls() {
    node('console-scope-select').disabled = busy || !group;
    for (const element of document.querySelectorAll('[data-private-action], [data-private-mail-provider], #add-gpt-account, dialog button, dialog input, dialog select, dialog textarea')) {
      element.disabled = busy || denied;
    }
    node('codex-auth-copy').disabled = busy || !node('codex-auth-url').value;
  }
  function clear() {
    generation++;
    accounts = []; mailboxes = []; editing = credential = mailboxTarget = mailTarget = authTarget = null;
    dialogs.forEach(dialog => { if (dialog.open) dialog.close(); });
    render();
  }
  async function api(suffix, options = {}) {
    const response = await fetch(path(suffix), {cache:'no-store', ...options,
      headers:{'Content-Type':'application/json', ...options.headers}});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if ([401,403,404].includes(response.status)) { denied = true; clear(); }
      throw new Error(data.detail || `HTTP ${response.status}`);
    }
    return data;
  }
  const write = (suffix, method, payload) => api(suffix, {method, body:JSON.stringify(payload)});
  async function perform(task, errorId = 'gpt-message') {
    if (busy || denied) return;
    busy = true; generation++; controls(); message('', false, errorId);
    try { await task(); }
    catch (error) { message(error.message, true, errorId); }
    finally { busy = false; controls(); }
  }
  function render() {
    const rows = accounts.map(item => {
      const quota = item.codex.map(record => renderCodexQuota(record, escape, value => new Date(value * 1000).toLocaleString('zh-CN', {hour12:false}))).join('<hr>');
      const secrets = [button('copy-login', '复制账号', item.key)];
      for (const [field, present, label] of [['password', item.has_gpt_password, '密码'], ['secret', item.has_totp_secret, '2FA']]) {
        secrets.push(`<details class="console-disclosure console-credential"><summary data-ui-text><span>${label}</span><small class="${present ? 'good' : 'muted'}">${present ? '已添加' : '未配置'}</small></summary><div class="actions">${present ? button(field === 'secret' ? 'totp-code' : 'password', `复制${label}`, item.key) : ''}${button(`edit-${field}`, present ? '修改' : '添加', item.key)}${present ? button(`clear-${field}`, '删除', item.key) : ''}</div></details>`);
      }
      const linked = item.mailbox_ids.map(id => mailboxes.find(mail => mail.name === id)?.email).filter(Boolean);
      secrets.push(`<details class="console-disclosure console-credential"><summary data-ui-text><span>监听邮箱</span><small class="muted">${linked.length} 个</small></summary><div class="actions">${button('mailboxes', '修改', item.key)}</div></details>`);
      return {key:item.key, html:`<tr data-item-action="[data-edit-gpt]" title="编辑 GPT 账号"><td><div class="account-line"><span class="email">${escape(item.login)}</span><span class="plan">${escape(item.codex[0]?.chatgpt_plan_type || 'GPT')}</span></div><div class="muted">${escape(scope.dataset.groupName)} · <span data-ui-text>小组私有</span></div>${renderAccountSubscription(item, escape)}</td><td>${quota || '<span data-ui-text class="muted">未提供</span>'}</td><td>${secrets.join('')}</td><td><div class="good">组内共享</div>${item.codex.map(record => `<div data-ui-text class="${record.reauth_required ? 'bad' : 'muted'}">${escape(record.reauth_required ? '需重新授权' : record.status || 'Codex 已关联')}</div>`).join('')}<div class="muted">${escape(linked.join('、'))}</div></td><td><div class="actions">${button('edit','编辑账号',item.key,'data-edit-gpt')}${button('auth',item.codex.length ? '重新授权' : '授权 Codex',item.key)}</div><details class="console-disclosure console-more"><summary data-ui-text>更多操作</summary><div class="console-more-content">${button('auth-files','已授权工作区',item.key)}${button('history','修改记录',item.key)}<div class="console-danger-actions">${button('delete','删除 GPT 账号',item.key)}</div></div></details></td></tr>`};
    });
    window.PagePerformance.renderRows(node('account-rows'), rows.length ? rows : [{key:'empty', html:`<tr><td colspan="5" class="muted">${denied ? '未加入小组或访问权限已撤销。' : '本组暂无 GPT 账号，可点击“添加 GPT 账号”创建。'}</td></tr>`}]);
    window.PagePerformance.renderRows(node('mailbox-rows'), mailboxes.length ? mailboxes.map(mail => ({key:mail.name, html:`<tr data-item-action="[data-mail-note]" title="编辑接码说明"><td>${escape(mail.email)}${mail.note ? `<div class="muted mailbox-note">${escape(mail.note)}</div>` : ''}</td><td>${escape(mail.provider)}</td><td data-ui-text>${escape(mail.enabled === false ? '已停用' : mail.status || '等待监听')}<div class="muted">${mail.authorized ? '已授权' : '待授权'}</div></td><td data-ui-text>仅本组</td><td><div class="actions">${button('mail-note','接码说明',mail.name,'data-mail-note')}${button('mail-history','接码记录',mail.name)}</div><details class="console-disclosure console-more"><summary data-ui-text>更多操作</summary><div class="console-more-content">${button('mail-reauth','重新授权',mail.name)}${button('mail-toggle',mail.enabled === false ? '启用监听' : '停用监听',mail.name)}<div class="console-danger-actions">${button('mail-delete','移除邮箱',mail.name)}</div></div></details></td></tr>`})) : [{key:'empty',html:'<tr><td colspan="5" class="muted">本组暂无邮箱，可添加 Gmail 或 Outlook。</td></tr>'}]);
    controls();
  }
  async function refresh(force = false) {
    if (!group || (!force && (busy || dialogs.some(dialog => dialog.open) || document.querySelector('.console-disclosure[open]')))) return;
    const version = ++generation;
    try {
      const [gpt, mail] = await Promise.all([api('/accounts'), api('/mailboxes')]);
      if (version !== generation) return;
      accounts = gpt.items; mailboxes = mail.items; denied = false;
      message(''); render();
    } catch (error) { if (version === generation || denied) message(error.message, true); }
  }
  function openAccount(item = null) {
    editing = item;
    node('gpt-account-form').reset();
    node('gpt-account-title').textContent = item ? '编辑 GPT 账号' : '添加 GPT 账号';
    node('gpt-login').value = item?.login || '';
    gptLoginCheck.open(item);
    node('gpt-subscription-end').value = item?.subscription_expires_on || item?.subscription_ends_on || '';
    node('gpt-subscription-status').innerHTML = item ? renderAccountSubscription(item, escape) : '';
    message('', false, 'gpt-account-error'); node('gpt-account-dialog').showModal();
  }
  function showAuth(item) {
    if (!node('private-auth-dialog').open) {
      node('private-auth-form').reset(); message('', false, 'private-auth-error');
    }
    authTarget = item;
    node('private-auth-account').textContent = item.login;
    node('private-auth-records').innerHTML = item.codex.map(record => `<div class="private-workspace"><strong>${escape(record.workspace_id || record.email)}</strong><p class="muted">${escape(record.status || '已导入')}</p><div class="actions"><a class="btn" href="${path(`/accounts/${encodeURIComponent(item.key)}/codex/${encodeURIComponent(record.id)}/auth`)}" download="auth.json">下载授权</a>${button('quota','刷新额度',record.id)}${button('auth-remove','移除授权',record.id)}</div></div>`).join('') || '<p class="muted">尚未上传 Codex 授权</p>';
    if (!node('private-auth-dialog').open) node('private-auth-dialog').showModal();
  }
  async function startMail(provider, name = null) {
    const data = await write('/mailboxes/auth/start', 'POST', {provider, account_name:name});
    const dialog = node('codex-auth-dialog');
    dialog.querySelector('h2').textContent = '邮箱授权';
    node('codex-auth-status').textContent = '打开授权页面，完成后回到邮箱池；Google 返回链接可在邮箱池中提交。';
    node('codex-auth-url').value = data.auth_url;
    node('codex-auth-open').href = data.auth_url; node('codex-auth-open').hidden = false;
    dialog.showModal();
  }
  async function copy(value) {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(value);
    else {
      const input = document.createElement('textarea'); input.value = value; document.body.append(input); input.select();
      try { if (!document.execCommand('copy')) throw new Error('请使用 HTTPS 或本机地址复制。'); }
      finally { input.remove(); }
    }
  }
  node('add-gpt-account').addEventListener('click', () => { if (!denied && !busy) openAccount(); });
  node('gpt-account-form').addEventListener('submit', event => {
    event.preventDefault();
    if (!gptLoginCheck.validate()) { message('请先核对关联的 Codex 授权并勾选确认。', true, 'gpt-account-error'); return; }
    const item = editing;
    perform(async () => {
      const payload = {login:node('gpt-login').value, subscription_expires_on:node('gpt-subscription-end').value};
      for (const [field, id] of [['password','gpt-initial-password'],['secret','gpt-initial-secret']]) if (node(id).value) payload[field] = node(id).value;
      if (item) payload.revision = item.revision;
      await write('/accounts' + (item ? '/' + encodeURIComponent(item.key) : ''), item ? 'PUT' : 'POST', payload);
      node('gpt-account-dialog').close(); await refresh(true);
    }, 'gpt-account-error');
  });
  for (const [field, prefix] of [['password','password'],['secret','totp']]) {
    node(`${prefix}-form`).addEventListener('submit', event => {
      event.preventDefault(); const item = credential;
      perform(async () => {
        await write(`/accounts/${encodeURIComponent(item.key)}`, 'PUT', {revision:item.revision, [field]:node(`${prefix}-input`).value});
        node(`${prefix}-dialog`).close(); await refresh(true);
      }, `${prefix}-error`);
    });
    node(`${prefix}-cancel`).addEventListener('click', () => { if (!busy) node(`${prefix}-dialog`).close(); });
  }
  function mailboxOptions() {
    const query = node('mailbox-search').value.trim().toLowerCase();
    node('mailbox-options').innerHTML = mailboxes.filter(mail => `${mail.email} ${mail.provider}`.toLowerCase().includes(query)).map(mail => `<label class="mailbox-option"><input type="checkbox" value="${escape(mail.name)}" ${mailboxTarget.mailbox_ids.includes(mail.name) ? 'checked' : ''}><span>${escape(mail.email)}<small class="muted"> · ${escape(mail.provider)}</small></span></label>`).join('') || '<p class="muted">暂无匹配邮箱，请先添加本组邮箱。</p>';
    node('mailbox-count').textContent = `已选择 ${mailboxTarget.mailbox_ids.length} 个邮箱`;
  }
  node('mailbox-search').addEventListener('input', mailboxOptions);
  node('mailbox-options').addEventListener('change', event => {
    const input = event.target.closest('input'); if (!input) return;
    mailboxTarget.mailbox_ids = input.checked ? [...new Set([...mailboxTarget.mailbox_ids, input.value])] : mailboxTarget.mailbox_ids.filter(id => id !== input.value);
    node('mailbox-count').textContent = `已选择 ${mailboxTarget.mailbox_ids.length} 个邮箱`;
  });
  node('mailbox-clear').addEventListener('click', () => { mailboxTarget.mailbox_ids = []; mailboxOptions(); });
  node('mailbox-form').addEventListener('submit', event => {
    event.preventDefault(); const item = mailboxTarget;
    perform(async () => {
      await write(`/accounts/${encodeURIComponent(item.key)}`, 'PUT', {revision:item.revision, mailbox_ids:item.mailbox_ids});
      node('mailbox-dialog').close(); await refresh(true);
    }, 'mailbox-error');
  });
  node('mail-note-form').addEventListener('submit', event => {
    event.preventDefault(); const item = mailTarget;
    perform(async () => {
      await write(`/mailboxes/${encodeURIComponent(item.name)}`, 'PUT', {note:node('mail-note-input').value});
      node('mail-note-dialog').close(); await refresh(true);
    }, 'mail-note-error');
  });
  node('mail-note-cancel').addEventListener('click', () => { if (!busy) node('mail-note-dialog').close(); });
  node('gmail-callback-form').addEventListener('submit', event => {
    event.preventDefault();
    perform(async () => { await write('/mailboxes/auth/complete', 'POST', {callback_url:node('gmail-callback-url').value}); node('gmail-callback-form').reset(); await refresh(true); }, 'mail-pool-message');
  });
  node('codex-auth-close').addEventListener('click', () => { if (!busy) node('codex-auth-dialog').close(); });
  node('codex-auth-copy').addEventListener('click', () => perform(() => copy(node('codex-auth-url').value), 'codex-auth-status'));
  node('private-auth-form').addEventListener('submit', event => {
    event.preventDefault(); const item = authTarget;
    perform(async () => {
      const file = node('private-auth-file').files[0];
      if (!file || file.size > 60000) throw new Error('请选择小于 60 KB 的完整 auth.json');
      await write(`/accounts/${encodeURIComponent(item.key)}/codex-auth`, 'PUT', {revision:item.revision, auth_json:await file.text()});
      node('private-auth-form').reset(); await refresh(true);
      const updated = accounts.find(account => account.key === item.key); if (updated) showAuth(updated);
    }, 'private-auth-error');
  });
  document.addEventListener('click', event => {
    const close = event.target.closest('[data-close-pool]');
    if (close && !busy) { node(close.dataset.closePool).close(); return; }
    const provider = event.target.closest('[data-private-mail-provider]');
    if (provider) { perform(() => startMail(provider.dataset.privateMailProvider), 'mail-pool-message'); return; }
    const trigger = event.target.closest('[data-private-action]');
    if (!trigger || busy || denied) return;
    const {privateAction:action, key} = trigger.dataset;
    const item = accounts.find(account => account.key === key);
    const mail = mailboxes.find(mailbox => mailbox.name === key);
    if (action === 'edit') { openAccount(item); return; }
    if (action === 'auth') { gptCodexAuth.open({...item, private_group_id:group, private_group_name:scope.dataset.groupName, private_account_key:item.key}); return; }
    if (action === 'auth-files') { showAuth(item); return; }
    if (action.startsWith('edit-')) {
      credential = item; const prefix = action === 'edit-password' ? 'password' : 'totp';
      node(`${prefix}-account`).textContent = item.login; node(`${prefix}-input`).value = '';
      message('', false, `${prefix}-error`); node(`${prefix}-dialog`).showModal(); return;
    }
    if (action === 'mailboxes') {
      mailboxTarget = {...item, mailbox_ids:[...item.mailbox_ids]}; node('mailbox-search').value = '';
      node('mailbox-account').textContent = item.login; message('', false, 'mailbox-error'); mailboxOptions(); node('mailbox-dialog').showModal(); return;
    }
    if (action === 'mail-note') {
      mailTarget = mail; node('mail-note-account').textContent = mail.email; node('mail-note-input').value = mail.note || '';
      message('', false, 'mail-note-error'); node('mail-note-dialog').showModal(); return;
    }
    perform(async () => {
      if (action === 'copy-login') await copy(item.login);
      else if (['password','totp-code'].includes(action)) await copy((await api(`/accounts/${encodeURIComponent(item.key)}/credentials/${action}`)).value);
      else if (action === 'history' || action === 'mail-history') {
        const data = await api(action === 'history' ? `/accounts/${encodeURIComponent(key)}/history` : `/mailboxes/${encodeURIComponent(key)}/history`);
        node('gpt-changes-account').textContent = item?.login || mail.email;
        node('gpt-changes-title').textContent = action === 'history' ? '修改记录' : '接码记录';
        node('gpt-changes-list').innerHTML = (data.items || []).map(entry => `<li><strong>${escape(entry.actor || entry.subject || entry.rule_name || '')}</strong><time class="muted"> ${escape(entry.created_at || entry.at || entry.received_at || entry.updated_at || '')}</time>${entry.descriptions ? `<ul>${entry.descriptions.map(text => `<li>${escape(text)}</li>`).join('')}</ul>` : `<p>${escape(entry.result_value || entry.code || entry.value || '')}</p>`}</li>`).join('') || '<li class="muted">暂无记录</li>';
        node('gpt-changes-status').textContent = ''; node('gpt-changes-dialog').showModal();
      } else if (action === 'mail-reauth') await startMail(mail.provider, mail.name);
      else if (action === 'quota' || action === 'auth-remove') {
        if (action === 'auth-remove' && !confirm('确认移除当前小组的这份 Codex 授权？')) return;
        const target = authTarget;
        await write(`/accounts/${encodeURIComponent(target.key)}/codex/${encodeURIComponent(key)}${action === 'quota' ? '/quota' : ''}`, action === 'quota' ? 'POST' : 'DELETE', {revision:target.revision});
        await refresh(true); const updated = accounts.find(account => account.key === target.key); if (updated) showAuth(updated);
      } else if (action === 'mail-toggle') { await write(`/mailboxes/${encodeURIComponent(key)}`, 'PUT', {enabled:mail.enabled === false}); await refresh(true); }
      else if (action === 'mail-delete') {
        if (!confirm(`确认从当前小组移除邮箱 ${mail.email}？将停止监听并解除本组 GPT 账号的邮箱关联。`)) return;
        await api(`/mailboxes/${encodeURIComponent(key)}`, {method:'DELETE'}); await refresh(true);
      } else if (action === 'delete' || action.startsWith('clear-')) {
        if (!confirm(action === 'delete' ? `确认删除当前小组的 GPT 账号 ${item.login}、登录信息、Codex 授权和修改记录？关联邮箱会保留。` : '确认删除当前小组账号的这项凭据？')) return;
        await write(`/accounts/${encodeURIComponent(key)}${action === 'delete' ? '' : '/credentials/'+action.slice(6)}`, 'DELETE', {revision:item.revision}); await refresh(true);
      }
      if (['copy-login','password','totp-code'].includes(action)) message('已复制。');
    }, action.startsWith('mail-') ? 'mail-pool-message' : ['quota','auth-remove'].includes(action) ? 'private-auth-error' : 'gpt-message');
  });
  dialogs.forEach(dialog => {
    dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
    dialog.addEventListener('close', () => {
      dialog.querySelectorAll('input[type="password"], input[type="file"], #gpt-initial-secret, #totp-input, #codex-auth-url, #gmail-callback-url').forEach(input => { input.value = ''; });
      if (dialog.id === 'codex-auth-dialog') { node('codex-auth-open').removeAttribute('href'); node('codex-auth-open').hidden = true; }
    });
  });
  window.ConsolePrivate = {canLeave:async () => !busy};
  window.addEventListener('beforeunload', event => { if (busy) { event.preventDefault(); event.returnValue = ''; } });
  document.addEventListener('test:view-enter', () => { clear(); refresh(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  setInterval(() => { if (!document.hidden) refresh(); }, 5000);
  render();
  const initial = refresh();
  window.WorkspacePage?.waitUntil(initial);
})();
