/* Shared identity confirmation. Secrets and one-use proofs stay in memory only. */
(() => {
  const security = window.SiteSecurity ||= {};
  const enabled = () => document.documentElement.dataset.accountSecurity === 'enabled';
  const available = () => Boolean(window.isSecureContext && window.SimpleWebAuthnBrowser?.browserSupportsWebAuthn() && navigator.credentials);
  let cancelCurrent, confirmationSequence = 0;
  // Limit HTTP transfers, including reading the body. Device prompts have their own lifetime.
  async function requestJSON(url, options = {}) {
    const {signal} = options;
    if (signal?.aborted) throw new DOMException('已取消', 'AbortError');
    const controller = new AbortController();
    const cancel = () => controller.abort();
    signal?.addEventListener('abort', cancel, {once:true});
    const timer = setTimeout(cancel, 15000);
    try {
      const response = await fetch(url, {cache:'no-store', ...options, signal:controller.signal});
      const data = await response.json();
      if (!response.ok) throw Object.assign(new Error(data.detail || '验证失败，请重试'), {code:data.code, status:response.status});
      return data;
    } catch (error) {
      if (signal?.aborted || error.status) throw error;
      const reason = controller.signal.aborted ? '网络响应超时' : '网络或服务暂时不可用';
      throw new Error(reason + (options.method && options.method !== 'GET'
        ? '，请先确认操作结果再重试。' : '，请检查网络后重试。'));
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener('abort', cancel);
    }
  }
  function api(url, body, signal) {
    return requestJSON(url, body === undefined ? {signal} :
      {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body), signal});
  }
  async function passkey({purpose = 'login', verification_ticket, name, target = '', signal, flow_id, useBrowserAutofill = false} = {}) {
    if (!available()) throw new Error('当前浏览器暂不支持通行密钥。请使用 HTTPS 网站或 http://localhost，并改用验证器完成本次操作。');
    if (signal?.aborted) throw new DOMException('验证已取消', 'AbortError');
    const options = await api('/api/auth/passkey/options', {purpose, verification_ticket, name, target, flow_id}, signal);
    const browser = window.SimpleWebAuthnBrowser;
    const cancel = () => browser.WebAuthnAbortService.cancelCeremony();
    signal?.addEventListener('abort', cancel, {once:true});
    let credential;
    try {
      if (signal?.aborted) throw new DOMException('验证已取消', 'AbortError');
      credential = await browser[purpose === 'register' ? 'startRegistration' : 'startAuthentication']({optionsJSON:options.publicKey, useBrowserAutofill});
      if (signal?.aborted) throw new DOMException('验证已取消', 'AbortError');
    }
    catch (error) {
      if (error.code === 'ERROR_INVALID_DOMAIN' || error.code === 'ERROR_INVALID_RP_ID' || error.name === 'SecurityError') {
        throw Object.assign(new Error(`通行密钥域名校验失败。请通过 ${options.origin || '网站设置中指定的域名'} 登录，不要用 IP 地址替代。地址正确时，请使用完整版本的 Chrome、Edge 或 Safari。`), {code:'passkey_origin_mismatch'});
      }
      if (error.name === 'NotAllowedError') throw new Error('通行密钥验证已取消或超时，请重试，也可以改用验证器。');
      if (error.name === 'InvalidStateError') throw new Error('此设备已保存相应通行密钥，请使用已有密钥或选择其他设备。');
      if (error.name === 'ConstraintError') throw new Error('此设备尚未提供所需的安全验证，请先设置 Windows Hello、Touch ID 或设备 PIN，也可以使用手机或安全密钥。');
      throw error;
    } finally { signal?.removeEventListener('abort', cancel); }
    try {
      return await api('/api/auth/passkey/verify', {challenge_id:options.challenge_id, credential}, signal);
    } catch (error) {
      error.credentialSubmitted = true;
      throw error;
    }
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
        methods.querySelectorAll('button').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.method === value)));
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
      function button(label, action, method) { const node = document.createElement('button'); node.type = 'button'; node.textContent = label; node.dataset.method = method || ''; node.setAttribute('aria-pressed','false'); node.addEventListener('click', action); methods.append(node); }
      if (state.has_passkey && available() && state.origin_matches !== false) button('使用通行密钥', () => run('passkey'));
      if (state.totp) button('使用验证器', () => choose('totp'), 'totp');
      if (state.password_allowed) button('使用密码', () => choose('password'), 'password');
      if (state.limited === 'recovery') button('继续重新绑定', () => run('recovery'));
      if (state.origin_matches === false && state.has_passkey) {
        const link = document.createElement('a'); link.href = new URL('/account#security',state.origin).href; link.textContent = '通过正确域名重新登录后使用通行密钥 ↗';
        dialog.querySelector('[data-message]').after(link);
      }
      if (!methods.children.length) status.textContent = state.origin_matches === false ? '当前网址不匹配，请通过上方链接重新登录后验证。' : '此设备暂时无法验证，请更换支持通行密钥的浏览器或重新登录后使用恢复码。';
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
  Object.assign(security, {confirmIdentity, passkey, api, requestJSON, passkeyAvailable:available});
  window.addEventListener('pagehide', () => { cancelCurrent?.(); window.SimpleWebAuthnBrowser?.WebAuthnAbortService.cancelCeremony(); });
  // The public login form keeps its ordinary password submission as a fallback.
  if (enabled() && document.getElementById('login-form') && !document.getElementById('login-form').hasAttribute('data-account-first')) {
    const form = document.getElementById('login-form'), button = document.createElement('button');
    button.type = 'button'; button.textContent = '使用通行密钥登录'; button.className = 'mode-link';
    button.style.cssText = 'margin:12px 0;background:transparent;color:var(--theme-link);';
    button.disabled = !available();
    if (!available()) button.title = '请使用支持通行密钥的浏览器及安全网站地址';
    form.append(button);
    const canonicalOrigin = document.documentElement.dataset.passkeyOrigin;
    if (canonicalOrigin && new URL(canonicalOrigin).origin !== location.origin) {
      button.disabled = true; button.title = '请通过配置的域名使用通行密钥';
      const hint = document.createElement('p'), link = document.createElement('a');
      hint.className = 'passkey-domain-hint'; hint.setAttribute('role','status');
      hint.append('当前地址可用密码登录；通行密钥请通过正确域名打开。');
      link.href = new URL('/login',canonicalOrigin).href; link.textContent = '打开通行密钥登录页 ↗';
      hint.append(document.createElement('br'),link); form.append(hint);
    }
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
