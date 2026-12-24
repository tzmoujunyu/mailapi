(() => {
  let cancelVerification, sessionChanges = 0, loginPending = false;
  window.SiteSecurity = {
    // The old cookie can expire before the response setting its replacement arrives.
    get changingSession() { return sessionChanges > 0; },
    beginSessionChange() {
      sessionChanges++;
      return rotated => {
        if (rotated) loginPending = false;
        if (--sessionChanges === 0 && loginPending) window.location.assign('/login');
      };
    },
    confirmPassword(message, {signal} = {}) {
      if (signal?.aborted) return Promise.resolve(null);
      cancelVerification?.();
      return new Promise(resolve => {
        const dialog = document.createElement('dialog');
        dialog.className = 'site-password';
        dialog.setAttribute('aria-label', '确认身份');
        dialog.innerHTML = '<form><h2>确认身份</h2><p data-message></p><label>当前密码<input name="current_password" type="password" autocomplete="current-password" maxlength="128" required></label><div class="site-password-actions"><button type="button" data-cancel>取消</button><button type="submit">确认</button></div></form>';
        dialog.querySelector('[data-message]').textContent = window.SiteLanguage?.t(message) || message;
        const input = dialog.querySelector('input');
        let finished = false;
        const finish = value => {
          if (finished) return;
          finished = true; input.value = '';
          signal?.removeEventListener('abort', cancel);
          if (cancelVerification === cancel) cancelVerification = null;
          dialog.close(); dialog.remove(); resolve(value);
        };
        const cancel = () => finish(null);
        cancelVerification = cancel;
        dialog.querySelector('form').addEventListener('submit', event => { event.preventDefault(); finish(input.value); });
        dialog.querySelector('[data-cancel]').addEventListener('click', cancel);
        dialog.addEventListener('cancel', event => { event.preventDefault(); cancel(); });
        dialog.addEventListener('close', cancel);
        signal?.addEventListener('abort', cancel, {once:true});
        document.body.append(dialog); dialog.showModal(); input.focus();
      });
    },
  };
  const roleNames = { user: '用户', manager: '普通管理员', finance_manager: '财务管理员', admin: 'admin' };
  const nativeFetch = window.fetch.bind(window);
  window.fetch = async (...args) => {
    const response = await nativeFetch(...args);
    if (response.status === 401) {
      if (sessionChanges) loginPending = true;
      else window.location.assign('/login');
    }
    if (response.status === 403 && typeof response.clone === 'function') {
      const data = await response.clone().json().catch(() => ({}));
      if (data.code === 'password_change_required' && location.pathname !== '/account') window.location.assign('/account?change_password=1');
      if (data.code === 'security_setup_required' && location.pathname !== '/account') window.location.assign('/account#security');
    }
    return response;
  };

  async function start() {
    const response = await fetch('/api/auth/me', { cache: 'no-store' });
    if (!response.ok) return;
    let { user, groups } = await response.json();
    const testSidebar = document.body.classList.contains('test-ui-page')
      ? document.querySelector('.test-ui-sidebar') : null;
    const bar = document.createElement('nav');
    bar.className = testSidebar ? 'test-ui-account' : 'site-session';
    bar.setAttribute('aria-label', '网站会话');
    const managementLink = document.body.classList.contains('test-ui-page')
      ? ''
      : '<a href="/admin/access" data-management hidden>网站账户与分组</a>';
    const consoleLink = '<a href="/admin">控制台</a>';
    bar.innerHTML = testSidebar
      ? '<a class="test-ui-avatar-button" href="/account"><span class="test-ui-avatar" aria-hidden="true"></span><span class="test-ui-nav-label" data-username></span></a>'
      : `<strong>账户中心</strong><span data-identity></span><span data-groups></span><a href="/account">账户信息</a>${managementLink}${consoleLink}<div class="site-session-actions"><span data-theme-control></span><button type="button" data-password>修改密码</button><button type="button" data-logout>退出登录</button></div>`;
    function renderIdentity() {
      const translate = value => window.SiteLanguage?.t(value) || value;
      const identity = bar.querySelector('[data-identity]'), groupNames = bar.querySelector('[data-groups]');
      if (identity) identity.textContent = `${user.username} · ${translate(roleNames[user.role])}`;
      if (groupNames) groupNames.textContent = groups.length
        ? `${translate('分组')} · ${groups.map(group => group.name).join('、')}` : translate('暂未加入分组');
      const avatar = bar.querySelector('.test-ui-avatar-button');
      if (avatar) {
        avatar.querySelector('.test-ui-avatar').textContent = Array.from(user.username).slice(0, 2).join('').toUpperCase();
        avatar.querySelector('[data-username]').textContent = user.username;
        avatar.setAttribute('aria-label', `${translate('账户信息')}：${user.username}`);
        avatar.title = translate('账户信息');
      }
      const management = bar.querySelector('[data-management]');
      if (management) management.hidden = !['admin', 'manager'].includes(user.role);
      const passwordBlocked = user.security_limited && !(user.security_limited === 'setup' && user.must_change_password);
      document.querySelectorAll('[data-password]').forEach(button => {
        button.disabled = Boolean(passwordBlocked);
        if (passwordBlocked) button.title = '请先完成账户安全验证';
        else if (button.title === '请先完成账户安全验证') button.removeAttribute('title');
      });
    }
    window.SiteSecurity.updateSessionUser = current => {
      if (user.id !== current.id) return;
      user = current;
      renderIdentity();
    };
    window.addEventListener('test:session', event => {
      ({user, groups} = event.detail);
      renderIdentity();
    });
    document.addEventListener('site:language', renderIdentity);
    document.addEventListener('click', event => {
      const link = event.target.closest('a[href]');
      if (!user.security_limited || !link) return;
      const url = new URL(link.href, location.href);
      if (url.origin !== location.origin || ['/account', '/login'].includes(url.pathname)) return;
      event.preventDefault(); event.stopImmediatePropagation();
      const status = document.getElementById('security-status');
      if (status) { status.textContent = '请先完成下方的账户安全验证，再使用其他功能。'; status.dataset.error = 'true'; document.getElementById('security')?.scrollIntoView({block:'center'}); }
      else location.assign('/account#security');
    }, {capture:true});
    if (testSidebar) {
      (document.querySelector('.test-ui-header-actions') || testSidebar.querySelector('.test-ui-sidebar-footer')).append(bar);
    } else document.body.prepend(bar);
    renderIdentity();
    if (!testSidebar) window.SiteTheme?.mount(bar.querySelector('[data-theme-control]'));
    async function mayExit() {
      if (window.TestNavigation?.canLeave) return window.TestNavigation.canLeave('/login');
      return window.AccountProfile?.canLeave ? window.AccountProfile.canLeave() : true;
    }
    document.addEventListener('click', async event => {
      const button = event.target.closest('[data-logout]');
      if (!button || button.disabled || event.defaultPrevented || !await mayExit() || button.disabled) return;
      button.disabled = true;
      try {
        const result = await fetch('/api/auth/logout', { method: 'POST' });
        if (!result.ok) throw new Error('退出失败，请重试');
        window.location.assign('/login');
      } catch (error) { button.disabled = false; button.textContent = error.message; }
    });

    const dialog = document.createElement('dialog');
    dialog.className = 'site-password';
    dialog.innerHTML = '<form><h2>修改本人密码</h2><p data-initial-password hidden data-ui-text>你的账户仍在使用初始密码，请设置一个新密码。</p><label>当前密码<input name="current_password" type="password" autocomplete="current-password" required></label><label>新密码（8–128 字符）<input name="new_password" type="password" autocomplete="new-password" required></label><p class="site-password-error" role="alert"></p><div class="site-password-actions"><button type="button" data-cancel>取消</button><button type="submit">保存并重新登录</button></div></form>';
    document.body.append(dialog);
    dialog.querySelector('[data-initial-password]').hidden = !user.must_change_password;
    const passwordButton = bar.querySelector('[data-password]');
    if (user.must_change_password && passwordButton) passwordButton.textContent = '修改初始密码';
    const openPasswordDialog = () => {
      if (dialog.open) return;
      dialog.querySelector('form').reset();
      dialog.querySelector('[role="alert"]').textContent = '';
      dialog.showModal();
    };
    document.addEventListener('click', async event => {
      const button = event.target.closest('[data-password]');
      if (button && !button.disabled && !event.defaultPrevented && await mayExit()) openPasswordDialog();
    });
    dialog.querySelector('[data-cancel]').hidden = Boolean(user.must_change_password);
    if (user.must_change_password) {
      const logout = document.createElement('button');
      logout.type = 'button'; logout.dataset.logout = ''; logout.textContent = '退出登录';
      dialog.querySelector('.site-password-actions').prepend(logout);
    }
    dialog.querySelector('[data-cancel]').addEventListener('click', () => dialog.close());
    dialog.addEventListener('cancel', event => { if (user.must_change_password) event.preventDefault(); });
    dialog.addEventListener('close', () => dialog.querySelector('form').reset());
    dialog.querySelector('form').addEventListener('submit', async event => {
      event.preventDefault();
      const submit = dialog.querySelector('[type="submit"]');
      submit.disabled = true;
      try {
        const result = await fetch('/api/auth/password', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(Object.fromEntries(new FormData(event.target))),
        });
        const data = await result.json();
        if (!result.ok) throw new Error(data.detail || '修改失败');
        window.location.assign('/login');
      } catch (error) { dialog.querySelector('[role="alert"]').textContent = error.message; }
      finally { submit.disabled = false; }
    });
    let initialPasswordPrompted = false;
    function promptInitialPassword() {
      if (window.SitePreview?.readOnly) return;
      if (user.security_limited && user.security_limited !== 'setup') return;
      if (user.must_change_password && !initialPasswordPrompted) {
        initialPasswordPrompted = true;
        openPasswordDialog();
      }
    }
    promptInitialPassword();
    window.addEventListener('test:navigation', promptInitialPassword);
  }
  start().catch(() => {});
})();
