(() => {
  const root = document.getElementById('security');
  if (!root || document.documentElement.dataset.accountSecurity !== 'enabled' || window.SitePreview?.readOnly || document.documentElement.dataset.userPreviewId) return;
  root.hidden = false;
  const node = id => document.getElementById(id), identity = window.SiteSecurity;
  const abort = new AbortController();
  let state, busy = false, dialog;
  function status(message = '', error = false) { node('security-status').textContent = message; node('security-status').dataset.error = String(error); }
  function controls(value) {
    busy = value;
    root.querySelectorAll('button').forEach(button => { button.disabled = value || button.dataset.locked === 'true'; });
  }
  async function load() {
    try {
      state = await identity.api('/api/auth/security', undefined, abort.signal);
      if (abort.signal.aborted) return;
      node('security-retry').hidden = true;
      node('security-badge').textContent = state.limited ? '等待验证' : state.enforced ? '已启用强验证' : '密码登录';
      node('security-policy').textContent = state.limited === 'recovery' ? '当前仅能重新绑定验证方式。绑定成功后才恢复业务访问。' : state.limited === 'setup' ? '请先绑定通行密钥或验证器，完成后才能使用网站功能。建议再准备一种备用验证方式，并离线保存恢复码。' : state.required ? '管理员必须使用通行密钥，或密码加验证器登录。本人财务资料每次操作需确认身份；财务审核查看完整资料的复核有效期为 10 分钟。' : '建议绑定通行密钥或验证器，启用后登录将要求强验证。恢复码只用于找回验证方式。';
      node('security-pending').hidden = state.limited !== 'mfa';
      node('security-methods').hidden = state.limited === 'mfa';
      node('security-optional').hidden = state.required || !state.enforced || Boolean(state.limited);
      node('security-admin-recovery').hidden = !state.can_reset_accounts;
      if (state.can_reset_accounts) {
        const users = await identity.api('/api/admin/users', undefined, abort.signal);
        const select = node('security-reset-user').querySelector('select'); select.replaceChildren();
        const empty = document.createElement('option'); empty.value = ''; empty.textContent = '请选择用户'; select.append(empty);
        for (const user of users.items.filter(user => user.role !== 'admin')) { const option = document.createElement('option'); option.value = user.id; option.textContent = user.username; select.append(option); }
      }
      node('security-login-passkey').hidden = !state.has_passkey;
      node('security-login-code').hidden = !state.totp;
      node('security-totp-description').textContent = state.totp ? '已绑定。使用验证器生成的 6 位动态验证码。已使用的验证码不能重复使用。' : '绑定 Google Authenticator、Microsoft Authenticator 等验证器，保留一种设备之外的备用方式。';
      node('security-add-totp').textContent = state.totp ? '更换验证器' : '绑定验证器';
      node('security-remove-totp').hidden = !state.totp;
      node('security-recovery-section').hidden = Boolean(state.limited) || !(state.totp || state.has_passkey);
      node('security-recovery-count').textContent = state.recovery_remaining ? `剩余 ${state.recovery_remaining} 个恢复码。只在生成时显示，请离线妥善保存。重新生成会让旧码全部失效。` : '尚未保存恢复码，建议现在生成。';
      const list = node('security-passkeys'); list.replaceChildren();
      for (const key of state.passkeys) {
        const row = document.createElement('div'); row.className = 'account-security-key';
        const text = document.createElement('div'), title = document.createElement('strong'), small = document.createElement('small');
        title.textContent = key.name;
        small.textContent = key.last_used_at ? `最近使用 ${new Date(key.last_used_at).toLocaleString()}` : '尚未用于登录';
        text.append(title, small);
        const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = '移除'; remove.title = `移除 ${key.name}`;
        if (state.passkeys.length === 1 && !state.totp) { remove.dataset.locked = 'true'; remove.disabled = true; remove.title = '请先添加另一种验证方式，再移除最后一把通行密钥'; }
        remove.addEventListener('click', () => manage('remove_passkey', key.id));
        row.append(text, remove); list.append(row);
      }
      const unsupported = !identity.passkeyAvailable();
      node('security-add-passkey').dataset.locked = String(unsupported);
      node('security-passkey-support').textContent = unsupported ? `此浏览器无法使用通行密钥。请通过 ${state.origin} 打开，或先绑定验证器。` : '';
      node('security-remove-totp').dataset.locked = String(!state.has_passkey);
      node('security-remove-totp').title = state.has_passkey ? '移除验证器' : '请先添加通行密钥，再移除验证器';
      controls(busy); status();
    } catch (error) { if (!abort.signal.aborted) { status(error.message, true); node('security-retry').hidden = false; } }
  }
  function modal(title, markup) {
    const element = document.createElement('dialog'); element.className = 'account-leave-dialog account-security-dialog';
    const heading = document.createElement('h2'); heading.textContent = title; element.append(heading);
    const content = document.createElement('div'); content.innerHTML = markup; element.append(content);
    element.addEventListener('close', () => {
      element.querySelectorAll('input,textarea').forEach(input => { input.value = ''; });
      element.querySelectorAll('img').forEach(image => { image.removeAttribute('src'); });
      element.replaceChildren(); element.remove(); if (dialog === element) dialog = null;
    }, {once:true});
    dialog = element; document.body.append(element); element.showModal(); return element;
  }
  function codes(values) {
    if (!values?.length) return;
    const view = modal('请保存恢复码', '<p>恢复码只显示这一次。每个只能使用一次；使用时仍需先验证密码，且只能重新绑定验证方式。请保存在离线安全位置，不要发送给他人。</p><pre></pre><form><label><input type="checkbox" required>我已保存在安全位置</label><div class="account-profile-actions"><button type="submit">完成</button></div></form>');
    view.querySelector('pre').textContent = values.join('\n');
    view.addEventListener('cancel', event => event.preventDefault());
    view.querySelector('form').addEventListener('submit', event => { event.preventDefault(); view.close(); });
    values.fill('');
  }
  async function run(callback) {
    if (busy) return;
    controls(true); status();
    try { await callback(); } catch (error) { if (!abort.signal.aborted) status(error.message, true); }
    finally { if (!abort.signal.aborted) controls(false); }
  }
  async function proof(message = '管理验证方式需要先确认身份。') { return identity.confirmIdentity('security.manage', message, {signal:abort.signal}); }
  async function complete(data) {
    await load();
    if (data.recovery_codes) codes(data.recovery_codes);
    if (data.user && !data.user.security_limited) {
      // Reload the account view with the rotated session and newly permitted data.
      if (!dialog) location.assign('/account#security');
      else dialog.addEventListener('close', () => location.assign('/account#security'), {once:true});
    }
  }
  node('security-add-passkey').addEventListener('click', () => run(async () => {
    const verified = await proof(); if (!verified) return;
    const view = modal('添加通行密钥', '<form><label>设备名称<input name="name" maxlength="64" value="我的设备" required autocomplete="off"></label><p>接下来请在设备提示中使用指纹、面容或 PIN。网站不会收到生物识别信息。</p><p role="status"></p><div class="account-profile-actions"><button type="button" data-cancel>取消</button><button type="submit">继续</button></div></form>');
    const deviceAbort = new AbortController();
    view.addEventListener('close', () => deviceAbort.abort(), {once:true});
    view.querySelector('[data-cancel]').addEventListener('click', () => view.close());
    view.querySelector('form').addEventListener('submit', async event => {
      event.preventDefault(); const submit = view.querySelector('[type="submit"]'); if (submit.disabled) return;
      submit.disabled = true;
      try {
        const data = await identity.passkey({purpose:'register', ...verified, name:view.querySelector('input').value, signal:deviceAbort.signal});
        view.close(); await complete(data);
      } catch (error) { if (view.open) { view.querySelector('[role="status"]').textContent = error.message + ' 请关闭后重新开始。'; } }
    });
  }));
  node('security-add-totp').addEventListener('click', () => run(async () => {
    const verified = await proof(); if (!verified) return;
    const setup = await identity.api('/api/auth/security/totp/options', verified, abort.signal);
    const view = modal('绑定验证器', '<form><p>用验证器扫描二维码，再输入验证码确认绑定。更换成功前原验证器仍有效。</p><img alt="验证器绑定二维码"><details><summary>无法扫码？查看设置密钥</summary><code></code></details><label>动态验证码<input name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required></label><p role="status"></p><div class="account-profile-actions"><button type="button" data-cancel>取消</button><button type="submit">确认绑定</button></div></form>');
    view.querySelector('img').src = setup.qr; view.querySelector('code').textContent = setup.secret;
    setup.qr = setup.secret = '';
    const setupAbort = new AbortController(); view.addEventListener('close', () => setupAbort.abort(), {once:true});
    view.querySelector('[data-cancel]').addEventListener('click', () => view.close());
    view.querySelector('form').addEventListener('submit', async event => {
      event.preventDefault(); const submit = view.querySelector('[type="submit"]'); if (submit.disabled) return;
      submit.disabled = true;
      try { const data = await identity.api('/api/auth/security/totp/verify', {setup_id:setup.setup_id, code:view.querySelector('input').value}, setupAbort.signal); view.close(); await complete(data); }
      catch (error) { if (view.open) { view.querySelector('input').value = ''; view.querySelector('[role="status"]').textContent = error.message + ' 请关闭后重新绑定。'; } }
    });
  }));
  async function manage(action, credential_id) {
    return run(async () => {
      const verified = await proof(action === 'disable' ? '确认关闭强验证：此操作将移除全部验证方式、恢复码，并退出其他会话。以后使用网站密码登录，请确认仍记得密码。' : '管理验证方式需要先确认身份。'); if (!verified) return;
      const data = await identity.api('/api/auth/security/manage', {...verified, action, credential_id}, abort.signal);
      await complete(data);
    });
  }
  node('security-remove-totp').addEventListener('click', () => manage('remove_totp'));
  node('security-disable').addEventListener('click', () => manage('disable'));
  node('security-regenerate').addEventListener('click', () => manage('recovery_codes'));
  node('security-login-passkey').addEventListener('click', () => run(async () => { const data = await identity.passkey({purpose:'complete', signal:abort.signal}); await complete(data); }));
  for (const [id, endpoint] of [['security-login-code', 'complete'], ['security-recover', 'recover']]) {
    node(id).addEventListener('submit', event => { event.preventDefault(); run(async () => {
      const input = event.target.querySelector('input');
      try { const data = await identity.api(`/api/auth/security/${endpoint}`, {code:input.value}, abort.signal); await complete(data); }
      finally { input.value = ''; }
    }); });
  }
  node('security-retry').addEventListener('click', load);
  node('security-reset-user').addEventListener('submit', event => { event.preventDefault(); run(async () => {
    const select = event.target.querySelector('select'), checked = event.target.querySelector('input');
    if (!select.value || !checked.checked) return;
    const verified = await identity.confirmIdentity('security.reset', `确认已人工核验 ${select.selectedOptions[0].textContent} 的身份，并重置此用户的全部验证方式。`, {target:select.value, signal:abort.signal});
    if (!verified) return;
    await identity.api('/api/auth/security/reset-user', {...verified, target_id:select.value, identity_checked:true}, abort.signal);
    checked.checked = false; status('已重置，该用户下次登录必须重新绑定验证方式。');
  }); });
  window.AccountSecurity = {canLeave:() => !busy && !dialog?.open};
  window.addEventListener('pagehide', () => { abort.abort(); dialog?.close(); });
  const ready = load();
  window.WorkspacePage?.waitUntil(ready);
})();
