(() => {
  const t = value => window.SiteLanguage?.t(value) || value;
  const root = document.getElementById('security');
  if (!root || document.documentElement.dataset.accountSecurity !== 'enabled' || window.SitePreview?.readOnly || document.documentElement.dataset.userPreviewId) return;
  if (!window.AccountProfile?.setLimited) root.hidden = false;
  const node = id => document.getElementById(id), identity = window.SiteSecurity;
  const abort = new AbortController();
  root.querySelector('.setup-logout').hidden = !document.documentElement.dataset.securityLimited;
  let state, busy = false, dialog;
  function status(message = '', error = false) { node('security-status').textContent = message; node('security-status').dataset.error = String(error); }
  function controls(value) {
    busy = value;
    root.querySelectorAll('button').forEach(button => { button.disabled = value || button.dataset.locked === 'true'; });
  }
  async function load() {
    node('security-retry').hidden = true;
    status('正在加载账户安全设置…');
    try {
      state = await identity.api('/api/auth/security', undefined, abort.signal);
      if (abort.signal.aborted) return;
      node('security-retry').hidden = true;
      const guided = ['setup','recovery'].includes(state.limited);
      const initial = state.limited === 'setup' && state.must_change_password;
      if (window.AccountProfile?.setLimited) window.AccountProfile.setLimited(state.limited);
      else document.querySelector('.account-page').dataset.limited = state.limited || '';
      node('security-steps').hidden = !guided || initial;
      node('security-change-initial').hidden = !initial;
      root.querySelector('.setup-logout').hidden = !state.limited;
      node('account-security-title').lastChild.textContent = initial ? '先修改初始密码' : state.limited === 'setup' ? '为账户添加登录保护' : state.limited === 'recovery' ? '重新绑定验证方式' : '账户安全';
      node('security-badge').textContent = state.limited ? '等待验证' : state.enforced ? '已启用强验证' : '密码登录';
      node('security-badge').dataset.state = state.limited ? 'pending' : state.enforced ? 'active' : 'inactive';
      node('security-policy').textContent = initial ? '更改密码后重新登录，再选择验证方式。'
        : state.limited === 'mfa' ? ''
        : state.limited === 'recovery' ? '当前仅能重新绑定验证方式。绑定成功后才恢复业务访问。'
        : state.limited === 'setup' ? '请选择一种方式完成首次设置。绑定后请保存恢复码，方便设备丢失时找回账户。'
        : state.required ? '管理员必须使用通行密钥，或密码加验证器登录。本人财务资料每次操作需确认身份；财务审核查看完整资料的复核有效期为 10 分钟。'
        : state.enforced ? '登录时需使用已绑定的验证方式。恢复码仅用于重新绑定。'
        : '可继续使用密码登录。若绑定通行密钥或验证器，之后登录时需使用已绑定的验证方式。';
      node('security-pending').hidden = state.limited !== 'mfa';
      node('security-methods').hidden = Boolean(initial) || state.limited === 'mfa';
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
        title.dataset.i18nSkip = '';
        title.textContent = key.name;
        small.textContent = key.last_used_at ? `最近使用 ${new Date(key.last_used_at).toLocaleString(document.documentElement.lang || 'zh-CN', {hour12:false})}` : '尚未用于登录';
        text.append(title, small);
        const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = '移除'; remove.title = `移除 ${key.name}`;
        if (state.passkeys.length === 1 && !state.totp) { remove.dataset.locked = 'true'; remove.disabled = true; remove.title = '请先添加另一种验证方式，再移除最后一把通行密钥'; }
        remove.addEventListener('click', () => manage('remove_passkey', key.id));
        row.append(text, remove); list.append(row);
      }
      const mismatch = state.origin_matches === false;
      const unsupported = !identity.passkeyAvailable() || mismatch;
      node('security-add-passkey').dataset.locked = String(unsupported);
      node('security-login-passkey').dataset.locked = String(unsupported);
      node('security-passkey-support').textContent = mismatch ? `当前网址与通行密钥域名不一致。请通过 ${state.origin} 重新登录后添加，不能用 127.0.0.1 替代 localhost。` : unsupported ? '此浏览器暂不支持通行密钥，请改用完整版本的 Chrome、Edge 或 Safari，或先绑定验证器。' : '';
      node('security-canonical-link').hidden = !mismatch;
      if (mismatch) node('security-canonical-link').href = new URL('/account#security', state.origin).href;
      node('security-remove-totp').dataset.locked = String(!state.has_passkey);
      node('security-remove-totp').title = state.has_passkey ? '移除验证器' : '请先添加通行密钥，再移除验证器';
      controls(busy); status();
    } catch (error) { if (!abort.signal.aborted) { status(error.message, true); node('security-retry').hidden = false; } }
  }
  let dialogSequence = 0;
  function modal(title, markup, {closable = true} = {}) {
    const element = document.createElement('dialog'); element.className = 'account-leave-dialog account-security-dialog';
    const heading = document.createElement('h2'); heading.textContent = title; heading.id = `account-dialog-title-${++dialogSequence}`; element.setAttribute('aria-labelledby',heading.id); element.append(heading);
    const content = document.createElement('div'); content.innerHTML = markup; element.append(content);
    const description = content.querySelector('p');
    if (description) { description.id = `account-dialog-description-${dialogSequence}`; element.setAttribute('aria-describedby',description.id); }
    const previousFocus = document.activeElement;
    if (closable) {
      const close = document.createElement('button'); close.type = 'button'; close.className = 'account-dialog-close'; close.title = '关闭窗口'; close.setAttribute('aria-label','关闭窗口');
      close.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg>';
      close.addEventListener('click', () => element.close()); element.append(close);
    }
    element.addEventListener('close', () => {
      element.querySelectorAll('input,textarea').forEach(input => { input.value = ''; });
      element.querySelectorAll('img').forEach(image => { image.removeAttribute('src'); });
      element.replaceChildren(); element.remove(); if (dialog === element) dialog = null;
      if (previousFocus?.isConnected) previousFocus.focus();
    }, {once:true});
    dialog = element; document.body.append(element); element.showModal(); return element;
  }
  function codes(values) {
    if (!values?.length) return;
    const view = modal('请保存恢复码', '<p>恢复码仅在生成时显示和下载。仅在通行密钥或验证器无法使用时使用，仍需先验证网站密码。使用后旧验证方式和整批旧恢复码会失效，请重新绑定并保存新码。请保存在安全位置，不要发送给他人。</p><pre></pre><button type="button" data-download-codes class="primary">下载恢复码（TXT）</button><p data-download-message class="account-profile-hint" role="status" aria-live="polite"></p><form><label><input type="checkbox" required>我已保存在安全位置</label><div class="account-profile-actions"><button type="submit">完成</button></div></form>', {closable:false});
    if (!node('security-steps').hidden) {
      const progress = node('security-steps').cloneNode(true);
      progress.removeAttribute('id'); progress.className = 'security-progress';
      progress.children[0].removeAttribute('aria-current');
      progress.children[1].setAttribute('aria-current', 'step');
      view.querySelector('p').before(progress);
      view.querySelector('input[type=checkbox]').addEventListener('change', event => {
        progress.querySelector('[aria-current]').removeAttribute('aria-current');
        progress.children[event.target.checked ? 2 : 1].setAttribute('aria-current', 'step');
      });
    }
    view.querySelector('pre').textContent = values.join('\n');
    let downloadUrl;
    const releaseDownload = () => { if (downloadUrl) { URL.revokeObjectURL(downloadUrl); downloadUrl = null; } };
    view.addEventListener('close', releaseDownload, {once:true});
    view.querySelector('[data-download-codes]').addEventListener('click', () => {
      const message = view.querySelector('[data-download-message]');
      let link;
      try {
        releaseDownload();
        const username = node('profile-username')?.textContent.trim();
        const text = [t('MILVLG 账户恢复码（请保密）'), t('网站：') + location.origin,
          ...(username && username !== '—' ? [t('账户：') + username] : []), t('保存时间：') + new Date().toISOString(), '',
          view.querySelector('pre').textContent, '', ...['使用方法：',
          '1. 在上述网站登录页输入用户名，选择“无法验证？恢复验证方式”。',
          '2. 输入网站密码，再输入其中一条完整恢复码。',
          '3. 重新绑定通行密钥或验证器，保存新生成的恢复码。', '',
          '恢复码不能直接进入业务页面。使用后旧验证方式和整批旧恢复码会失效。',
          '重新生成恢复码也会让旧码全部失效。请妥善保管，不要发送给他人。'].map(t), ''].join('\r\n');
        downloadUrl = URL.createObjectURL(new Blob(['\ufeff', text], {type:'text/plain;charset=utf-8'}));
        link = document.createElement('a'); link.href = downloadUrl;
        link.download = `MILVLG-recovery-codes-${location.host.replace(/[^a-zA-Z0-9.-]/g, '-')}-${new Date().toISOString().slice(0,10)}.txt`;
        view.append(link);
        const click = new MouseEvent('click', {bubbles:true, cancelable:true});
        if (!link.dispatchEvent(click)) throw new Error('download cancelled');
        message.textContent = '已发起下载，请确认文件已保存后勾选。'; message.dataset.error = 'false';
      } catch {
        releaseDownload(); message.textContent = '未能发起下载，请重试，或手动保存上方恢复码。'; message.dataset.error = 'true';
      } finally { link?.remove(); }
    });
    values.fill('');
    return new Promise(resolve => {
      let saved = false;
      view.addEventListener('cancel', event => event.preventDefault());
      view.querySelector('form').addEventListener('submit', event => {
        event.preventDefault();
        if (!view.querySelector('input[type=checkbox]').checked) return;
        saved = true;
        view.close();
      });
      view.addEventListener('close', () => resolve(saved), {once:true});
    });
  }
  async function run(callback) {
    if (busy) return;
    controls(true); status();
    try { await callback(); } catch (error) { if (!abort.signal.aborted) status(error.message, true); }
    finally { if (!abort.signal.aborted) controls(false); }
  }
  async function proof(message = '管理验证方式需要先确认身份。') { return identity.confirmIdentity('security.manage', message, {signal:abort.signal}); }
  async function complete(request, view) {
    const finish = identity.beginSessionChange?.();
    let data;
    try {
      data = await request;
      view?.close();
      if (data.user) identity.updateSessionUser?.(data.user);
      if (data.recovery_codes?.length && !await codes(data.recovery_codes)) return;
      if (data.user && !data.user.security_limited) location.reload();
      else await load();
    } finally { finish?.(Boolean(data?.user)); }
  }
  node('security-add-passkey').addEventListener('click', () => run(async () => {
    let verified = await proof(); if (!verified) return;
    const view = modal('添加通行密钥', '<form><p>保存到系统或密码管理器，以后使用指纹、面容或设备 PIN 登录。</p><label>设备名称<input name="name" maxlength="64" value="我的设备" required autocomplete="off" autofocus></label><div class="account-device-options"><span>macOS · Touch ID / 系统密码</span><span>Windows · Windows Hello</span><span>也可选择手机或安全密钥</span></div><p role="status" aria-live="polite"></p><div class="account-profile-actions"><button type="button" data-cancel>取消</button><button type="submit">继续</button></div></form>');
    view.querySelector('[name="name"]').value = t('我的设备');
    const deviceAbort = new AbortController();
    view.addEventListener('close', () => deviceAbort.abort(), {once:true});
    view.querySelector('[data-cancel]').addEventListener('click', () => view.close());
    view.querySelector('form').addEventListener('submit', async event => {
      event.preventDefault(); const submit = view.querySelector('[type="submit"]'); if (submit.disabled) return;
      submit.disabled = true;
      try {
        if (!verified) verified = await proof('请重新确认身份，再次添加通行密钥。');
        if (!verified) return;
        await complete(identity.passkey({purpose:'register', ...verified, name:view.querySelector('input').value, signal:deviceAbort.signal}), view);
      } catch (error) { if (view.open) { verified = null; view.querySelector('[role="status"]').textContent = error.message; submit.textContent = '重新验证并重试'; } }
      finally { if (view.open) submit.disabled = false; }
    });
  }));
  node('security-add-totp').addEventListener('click', () => run(async () => {
    const verified = await proof(); if (!verified) return;
    const setup = await identity.api('/api/auth/security/totp/options', verified, abort.signal);
    const view = modal('绑定验证器', '<form><p>使用 Google Authenticator 或 Microsoft Authenticator 扫码，再输入 6 位验证码。更换成功前原验证器仍有效。</p><div class="account-qr-panel"><img alt="验证器绑定二维码"></div><details><summary>无法扫码？使用设置密钥</summary><p>在验证器中选择手动添加，类型选择“基于时间”。</p><code></code></details><label>动态验证码<input name="code" class="account-otp-input" placeholder="000000" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required autofocus aria-describedby="account-otp-hint"></label><p id="account-otp-hint" class="account-profile-hint">输入验证器中当前显示的 6 位数字。</p><p role="status" aria-live="polite"></p><div class="account-profile-actions"><button type="button" data-cancel>取消</button><button type="submit">确认绑定</button></div></form>');
    view.querySelector('img').src = setup.qr; view.querySelector('code').textContent = setup.secret;
    setup.qr = setup.secret = '';
    const setupAbort = new AbortController(); view.addEventListener('close', () => setupAbort.abort(), {once:true});
    view.querySelector('[data-cancel]').addEventListener('click', () => view.close());
    view.querySelector('form').addEventListener('submit', async event => {
      event.preventDefault(); const submit = view.querySelector('[type="submit"]'); if (submit.disabled) return;
      submit.disabled = true;
      try { await complete(identity.api('/api/auth/security/totp/verify', {setup_id:setup.setup_id, code:view.querySelector('input').value}, setupAbort.signal), view); }
      catch (error) { if (view.open) { view.querySelector('input').value = ''; view.querySelector('[role="status"]').textContent = error.message + ' 请关闭后重新绑定。'; } }
    });
  }));
  async function manage(action, credential_id) {
    return run(async () => {
      const verified = await proof(action === 'disable' ? '确认关闭强验证：此操作将移除全部验证方式、恢复码，并退出其他会话。以后使用网站密码登录，请确认仍记得密码。' : '管理验证方式需要先确认身份。'); if (!verified) return;
      await complete(identity.api('/api/auth/security/manage', {...verified, action, credential_id}, abort.signal));
    });
  }
  node('security-remove-totp').addEventListener('click', () => manage('remove_totp'));
  node('security-disable').addEventListener('click', () => manage('disable'));
  node('security-regenerate').addEventListener('click', () => manage('recovery_codes'));
  node('security-login-passkey').addEventListener('click', () => run(() => complete(identity.passkey({purpose:'complete', signal:abort.signal}))));
  for (const [id, endpoint] of [['security-login-code', 'complete'], ['security-recover', 'recover']]) {
    node(id).addEventListener('submit', event => { event.preventDefault(); run(async () => {
      const input = event.target.querySelector('input');
      try { await complete(identity.api(`/api/auth/security/${endpoint}`, {code:input.value}, abort.signal)); }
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
  let initialLoad;
  function ensureLoaded() { return initialLoad ||= load(); }
  window.AccountSecurity = {ensureLoaded, canLeave:() => !busy && !dialog?.open};
  window.addEventListener('beforeunload', event => {
    if (dialog?.open && dialog.querySelector('[data-download-codes]')) {
      event.preventDefault(); event.returnValue = '';
    }
  });
  window.addEventListener('pagehide', () => { abort.abort(); dialog?.close(); });
  if (!root.hidden) {
    const ready = ensureLoaded();
    window.WorkspacePage?.waitUntil(ready);
  }
})();
