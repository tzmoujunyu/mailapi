/* Shared identity confirmation. Secrets and one-use proofs stay in memory only. */
(() => {
  const security = window.SiteSecurity ||= {};
  const enabled = () => document.documentElement.dataset.accountSecurity === 'enabled';
  const available = () => window.isSecureContext && window.PublicKeyCredential && navigator.credentials;
  let cancelCurrent, confirmationSequence = 0;
  const encode = value => {
    if (!value) return null;
    return btoa(String.fromCharCode(...new Uint8Array(value))).replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '');
  };
  const decode = value => Uint8Array.from(atob(value.replaceAll('-', '+').replaceAll('_', '/')), c => c.charCodeAt(0));
  async function api(url, body, signal) {
    const response = await fetch(url, {cache:'no-store', ...(body === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)}), signal});
    const data = await response.json();
    if (!response.ok) throw Object.assign(new Error(data.detail || '验证失败，请重试'), {code:data.code});
    return data;
  }
  async function passkey({purpose = 'login', verification_ticket, name, target = '', signal} = {}) {
    if (!available()) throw new Error('当前浏览器暂不支持通行密钥。请使用 HTTPS 网站或 http://localhost，并改用验证器完成本次操作。');
    const options = await api('/api/auth/passkey/options', {purpose, verification_ticket, name, target}, signal);
    const publicKey = options.publicKey;
    publicKey.challenge = decode(publicKey.challenge);
    if (publicKey.user) publicKey.user.id = decode(publicKey.user.id);
    for (const field of ['allowCredentials', 'excludeCredentials']) {
      for (const credential of publicKey[field] || []) credential.id = decode(credential.id);
    }
    let credential;
    try { credential = await navigator.credentials[purpose === 'register' ? 'create' : 'get']({publicKey, signal}); }
    catch (error) {
      if (error.name === 'NotAllowedError') throw new Error('通行密钥验证已取消或超时，请重试，也可以改用验证器。');
      throw error;
    }
    if (!credential) throw new Error('未收到通行密钥响应');
    const response = {};
    for (const key of ['clientDataJSON', 'attestationObject', 'authenticatorData', 'signature', 'userHandle']) {
      if (credential.response[key] != null) response[key] = encode(credential.response[key]);
    }
    return api('/api/auth/passkey/verify', {challenge_id:options.challenge_id, credential:{id:credential.id, rawId:encode(credential.rawId), type:credential.type, response,
      clientExtensionResults:credential.getClientExtensionResults?.() || {}}}, signal);
  }
  async function confirmIdentity(purpose, message, {signal, target = ''} = {}) {
    if (signal?.aborted || window.SitePreview?.readOnly) return null;
    if (!enabled()) {
      const password = await security.confirmPassword(message, {signal});
      return password === null ? null : {current_password:password};
    }
    const sequence = ++confirmationSequence;
    cancelCurrent?.();
    const state = await api('/api/auth/security', undefined, signal);
    if (signal?.aborted || sequence !== confirmationSequence) return null;
    return new Promise(resolve => {
      const dialog = document.createElement('dialog'), abort = new AbortController();
      dialog.className = 'site-password account-identity-dialog';
      dialog.setAttribute('aria-label', '确认身份');
      dialog.innerHTML = '<form><h2>确认身份</h2><p data-message></p><div class="site-password-actions" data-methods></div><label data-label hidden><span></span><input autocomplete="off" maxlength="128"></label><p role="status" aria-live="polite"></p><div class="site-password-actions"><button type="button" data-cancel>取消</button><button type="submit" data-submit hidden>确认</button></div></form>';
      dialog.querySelector('[data-message]').textContent = message;
      const input = dialog.querySelector('input'), status = dialog.querySelector('[role="status"]'), methods = dialog.querySelector('[data-methods]');
      let method, busy = false, finished = false;
      function finish(value) {
        if (finished) return;
        finished = true; input.value = ''; abort.abort(); signal?.removeEventListener('abort', cancel);
        if (cancelCurrent === cancel) cancelCurrent = null;
        dialog.close(); dialog.remove(); resolve(value);
      }
      const cancel = () => finish(null);
      cancelCurrent = cancel;
      function choose(value) {
        if (busy) return;
        method = value; input.value = ''; status.textContent = '';
        dialog.querySelector('[data-label]').hidden = false;
        dialog.querySelector('[data-submit]').hidden = false;
        dialog.querySelector('[data-label] span').textContent = value === 'totp' ? '验证器动态验证码' : '当前密码';
        input.type = value === 'password' ? 'password' : 'text'; input.inputMode = value === 'totp' ? 'numeric' : 'text';
        input.autocomplete = value === 'totp' ? 'one-time-code' : 'current-password'; input.maxLength = value === 'totp' ? 6 : 128; input.focus();
      }
      async function run(value) {
        if (busy) return;
        busy = true;
        dialog.querySelectorAll('button:not([data-cancel])').forEach(button => { button.disabled = true; });
        status.textContent = value === 'passkey' ? '请在设备上完成验证…' : '正在验证…';
        try {
          const data = value === 'passkey' ? await passkey({purpose, target, signal:abort.signal}) : await api('/api/auth/security/verify', {method:value, value:input.value, purpose, target}, abort.signal);
          finish({verification_ticket:data.verification_ticket});
        } catch (error) { if (!finished) { status.textContent = error.message; input.value = ''; input.focus(); } }
        finally { busy = false; if (!finished) dialog.querySelectorAll('button').forEach(button => { button.disabled = false; }); }
      }
      function button(label, action) { const node = document.createElement('button'); node.type = 'button'; node.textContent = label; node.addEventListener('click', action); methods.append(node); }
      if (state.has_passkey && available()) button('使用通行密钥', () => run('passkey'));
      if (state.totp) button('使用验证器', () => choose('totp'));
      if (state.password_allowed) button('使用密码', () => choose('password'));
      if (state.limited === 'recovery') button('继续重新绑定', () => run('recovery'));
      if (!methods.children.length) status.textContent = '此设备暂时无法验证，请更换支持通行密钥的浏览器或重新登录后使用恢复码。';
      dialog.querySelector('form').addEventListener('submit', event => { event.preventDefault(); if (method && input.value) run(method); });
      dialog.querySelector('[data-cancel]').addEventListener('click', cancel);
      dialog.addEventListener('cancel', event => { event.preventDefault(); cancel(); });
      dialog.addEventListener('close', cancel);
      signal?.addEventListener('abort', cancel, {once:true});
      document.body.append(dialog); dialog.showModal();
      if (!state.has_passkey && state.totp) choose('totp');
      else if (!state.has_passkey && state.password_allowed) choose('password');
    });
  }
  Object.assign(security, {confirmIdentity, passkey, api, passkeyAvailable:available});
  window.addEventListener('pagehide', () => cancelCurrent?.());
  // The public login form keeps its ordinary password submission as a fallback.
  if (enabled() && document.getElementById('login-form')) {
    const form = document.getElementById('login-form'), button = document.createElement('button');
    button.type = 'button'; button.textContent = '使用通行密钥登录'; button.className = 'mode-link';
    button.style.cssText = 'margin:12px 0;background:transparent;color:var(--theme-link);';
    button.disabled = !available();
    if (!available()) button.title = '请使用支持通行密钥的浏览器及安全网站地址';
    form.append(button);
    button.addEventListener('click', async () => {
      if (button.disabled) return;
      button.disabled = true;
      const status = form.querySelector('.error'); status.textContent = '请在设备上完成验证…';
      try { const data = await passkey(); location.assign(data.user.must_change_password ? '/account?change_password=1' : '/'); }
      catch (error) { status.textContent = error.message; }
      finally { button.disabled = false; }
    });
  }
})();
