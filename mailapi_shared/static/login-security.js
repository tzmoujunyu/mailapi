/* Account-first UI. The server owns the selected identity and every verification step. */
(() => {
  async function start() {
    const form = document.querySelector('[data-account-first]');
    if (!form) return;
    const $ = id => document.getElementById('login-' + id);
    const username = form.elements.username, password = form.elements.password;
    const code = form.elements.totp_code, recovery = form.elements.recovery_code;
    let flow = null, step = 'username', verifiedPassword = false, recovering = false;
    let busy = false, sequence = 0, operation, automatic, pendingFocus = false, autoReady = Promise.resolve();
    const canonical = document.documentElement.dataset.passkeyOrigin;
    const originMatches = !canonical || new URL(canonical).origin === location.origin;
    const passkeysAvailable = () => originMatches && window.SiteSecurity.passkeyAvailable();
    if (!originMatches) {
      $('origin-hint').hidden = false;
      $('origin-link').href = new URL('/login', canonical).href;
    }
    function clearSecrets() {
      for (const input of [password, code, recovery]) { input.value = ''; input.removeAttribute('aria-invalid'); }
      password.type = 'password';
      $('show-password').setAttribute('aria-pressed', 'false');
      $('show-password').setAttribute('aria-label', '显示密码'); $('show-password').title = '显示密码';
    }
    function controls() {
      if (busy) form.setAttribute('aria-busy', 'true'); else form.removeAttribute('aria-busy');
      for (const button of form.querySelectorAll('button')) button.disabled = busy && button.id !== 'login-change';
      if (step === 'passkey' && !passkeysAvailable()) $('submit').disabled = true;
      username.disabled = busy;
      username.readOnly = step !== 'username';
      password.disabled = step !== 'password' || busy;
      code.disabled = step !== 'totp' || busy;
      recovery.disabled = step !== 'recovery' || busy;
      const labels = {username:'继续', password:'登录', totp:'验证并登录', passkey:'使用通行密钥', recovery:'恢复验证方式', done:'已验证'};
      $('submit').textContent = busy ? step === 'passkey' ? '请在设备上完成验证…' : '正在验证…' : labels[step];
    }
    function show(next, focus = true) {
      step = next; clearSecrets(); $('error').textContent = ''; $('status').textContent = '';
      $('name-field').hidden = step !== 'username';
      $('identity').hidden = step === 'username';
      $('username').textContent = flow?.username || username.value.trim();
      for (const [name, active] of [['password','password'], ['code','totp'], ['recovery','recovery']]) $(name+'-field').hidden = step !== active;
      $('passkey-hint').hidden = step !== 'passkey';
      $('passkey-hint').querySelector('span').textContent = passkeysAvailable()
        ? '使用指纹、面容、设备 PIN 或安全密钥完成验证。'
        : '此浏览器或地址暂不能使用通行密钥。请更换支持的浏览器，或使用恢复码重新绑定验证方式。';
      $('title').textContent = {username:'登录账户', password:'输入密码', totp:'验证身份', passkey:'使用通行密钥', recovery:'恢复验证方式', done:'验证成功'}[step];
      $('description').textContent = {
        username:'输入用户名，继续验证身份。',
        password:recovering ? '先验证网站密码，再使用一次性恢复码。' : '输入当前账户的网站密码。',
        totp:'密码已通过。输入验证器中的 6 位动态验证码。',
        passkey:verifiedPassword ? '密码已通过，请继续使用已绑定的通行密钥。' : '使用已绑定的通行密钥，也可以选择其他方式。',
        recovery:'恢复码仅用于重新绑定验证方式。提交后旧验证方式和整批旧恢复码将失效，重新绑定后才能进入网站。', done:'正在进入网站…',
      }[step];
      let alternative = '';
      if (step === 'passkey') alternative = verifiedPassword ? flow?.totp ? '使用验证器' : '' : '使用密码登录';
      if (step === 'totp' && flow?.has_passkey && passkeysAvailable()) alternative = '使用通行密钥';
      if (step === 'password' && flow?.step === 'passkey' && passkeysAvailable()) alternative = '使用通行密钥';
      if (step === 'recovery') alternative = flow?.totp ? '返回验证器' : '返回通行密钥';
      $('alternative').textContent = alternative; $('alternative').hidden = !alternative;
      $('recover').hidden = !['passkey','totp'].includes(step);
      controls();
      if (focus) {
        if (busy) pendingFocus = true;
        else focusCurrent();
      }
    }
    function focusCurrent() { (step === 'username' ? username : step === 'password' ? password : step === 'totp' ? code : step === 'recovery' ? recovery : $('submit')).focus(); }
    async function request(url, body, signal) {
      const timeout = new AbortController();
      const cancel = () => timeout.abort();
      signal?.addEventListener('abort', cancel, {once:true});
      if (signal?.aborted) cancel();
      const timer = setTimeout(cancel, 15000);
      try { return await window.SiteSecurity.api(url, body, timeout.signal); }
      catch (error) {
        if (timeout.signal.aborted && !signal?.aborted) throw new Error('网络响应超时，请重试。');
        throw error;
      } finally { clearTimeout(timer); signal?.removeEventListener('abort', cancel); }
    }
    async function stopAutomatic() {
      automatic?.abort();
      await autoReady.catch(() => {});
    }
    function finish(data) {
      const user = data.user;
      const url = user.must_change_password ? '/account?change_password=1' : user.security_limited ? '/account#security' : '/';
      flow = null; show('done', false); busy = true; controls();
      $('enter').href = url; $('enter').hidden = false;
      location.assign(url);
    }
    function apply(progress, {focus = true} = {}) {
      if (['done','setup'].includes(progress.step)) {
        if (progress.user) finish(progress);
        else location.assign('/account#security');
        return;
      }
      flow = progress.flow_id ? {...flow, ...progress} : null;
      if (flow?.username) username.value = flow.username;
      verifiedPassword = Boolean(flow && ('totp' in flow || 'has_passkey' in flow));
      const preferred = progress.step === 'passkey' && !passkeysAvailable() && !verifiedPassword ? 'password' : progress.step;
      show(preferred === 'autofill' ? 'username' : verifiedPassword && recovering ? 'recovery' : preferred, focus);
    }
    async function run(action) {
      if (busy) return;
      const stamp = ++sequence;
      operation = new AbortController(); const signal = operation.signal;
      busy = true; $('error').textContent = ''; controls();
      try { await action(signal, stamp); }
      catch (error) {
        if (stamp !== sequence || signal.aborted) return;
        if (['login_flow_expired','verification_expired'].includes(error.code) || (error.status === 401 && step !== 'password')) {
          flow = null; verifiedPassword = false; recovering = false; show('username');
        }
        $('error').textContent = error.message;
        const input = step === 'password' ? password : step === 'totp' ? code : step === 'recovery' ? recovery : username;
        input.value = step === 'username' ? input.value : ''; input.setAttribute('aria-invalid', 'true'); input.focus();
        pendingFocus = true;
      } finally { if (stamp === sequence) { busy = step === 'done'; controls(); if (pendingFocus && !busy) { pendingFocus = false; focusCurrent(); } } }
    }
    async function autofill() {
      const stamp = sequence;
      if (!passkeysAvailable() || !window.PublicKeyCredential?.isConditionalMediationAvailable) return;
      if (!await window.PublicKeyCredential.isConditionalMediationAvailable() || stamp !== sequence || step !== 'username') return;
      const abort = new AbortController(); automatic = abort;
      try {
        // Finish allocating the browser-bound attempt before a manual start can replace it.
        autoReady = request('/api/auth/login/start', {username:'', autofill:true});
        const attempt = await autoReady;
        if (abort.signal.aborted || stamp !== sequence) return;
        const result = await window.SiteSecurity.passkey({flow_id:attempt.flow_id, useBrowserAutofill:true, signal:abort.signal});
        if (!abort.signal.aborted && stamp === sequence && step === 'username') finish(result);
      } catch (error) {
        // A returned credential can outlive its server challenge; do not silently swallow that failure.
        if (!abort.signal.aborted && stamp === sequence && step === 'username' && error.status) {
          $('error').textContent = ['login_flow_expired','verification_expired'].includes(error.code)
            ? '通行密钥登录步骤已过期，请输入用户名后继续。'
            : '通行密钥未完成验证，请输入用户名后继续，也可以稍后重试。';
        }
      }
    }
    form.addEventListener('input', event => {
      if (event.target.getAttribute('aria-invalid') !== 'true') return;
      event.target.removeAttribute('aria-invalid');
      $('error').textContent = '';
    });
    form.addEventListener('submit', event => {
      event.preventDefault();
      if (busy) return;
      const value = step === 'username' ? username.value.trim() : step === 'password' ? password.value : step === 'totp' ? code.value : recovery.value;
      if (step === 'username' && !value) {
        $('error').textContent = '请输入用户名';
        username.setAttribute('aria-invalid', 'true');
        username.focus();
        return;
      }
      run(async (signal, stamp) => {
        await stopAutomatic();
        if (signal.aborted || stamp !== sequence) return;
        if (step === 'username') {
          const result = await request('/api/auth/login/start', {username:value}, signal);
          if (stamp === sequence) apply(result);
        } else if (step === 'password') {
          const result = await request('/api/auth/login', {flow_id:flow.flow_id, password:value}, signal);
          if (stamp !== sequence) return;
          if (result.user.security_limited === 'mfa') apply({...flow, ...result.login});
          else finish(result);
        } else if (step === 'passkey') {
          const result = await window.SiteSecurity.passkey({flow_id:flow.flow_id, purpose:verifiedPassword ? 'complete' : 'login', signal});
          if (stamp === sequence) finish(result);
        } else if (['totp','recovery'].includes(step)) {
          const url = step === 'totp' ? '/api/auth/security/complete' : '/api/auth/security/recover';
          const result = await request(url, {flow_id:flow.flow_id, code:value}, signal);
          if (stamp === sequence) finish(result);
        }
      });
    });
    $('change').addEventListener('click', async () => {
      const previous = flow?.flow_id;
      const cancelled = ++sequence; operation?.abort(); busy = false; verifiedPassword = false; recovering = false;
      flow = null; username.value = ''; show('username');
      await stopAutomatic();
      if (previous) {
        try { await request('/api/auth/login/cancel', {flow_id:previous}); }
        catch { if (sequence === cancelled) $('error').textContent = '未能确认取消。继续登录时会重新验证账户。'; }
      }
    });
    $('alternative').addEventListener('click', () => {
      if (busy) return;
      recovering = false;
      show(step === 'passkey' ? verifiedPassword ? 'totp' : 'password' : step === 'recovery' ? flow?.totp ? 'totp' : 'passkey' : 'passkey');
    });
    $('recover').addEventListener('click', () => { if (!busy) { recovering = true; show(verifiedPassword ? 'recovery' : 'password'); } });
    $('show-password').addEventListener('click', () => {
      const revealed = password.type === 'password'; password.type = revealed ? 'text' : 'password';
      const label = revealed ? '隐藏密码' : '显示密码';
      $('show-password').setAttribute('aria-label', label); $('show-password').title = label;
      $('show-password').setAttribute('aria-pressed', String(revealed));
    });
    code.addEventListener('paste', event => {
      const value = event.clipboardData?.getData('text')?.replace(/[\s-]/g, '');
      if (!/^\d{6}$/.test(value)) return;
      event.preventDefault();
      code.value = value;
      code.dispatchEvent(new Event('input', {bubbles:true}));
    });
    code.addEventListener('input', () => { code.value = code.value.replace(/[^0-9]/g, '').slice(0,6); });
    window.addEventListener('pagehide', () => { sequence++; operation?.abort(); automatic?.abort(); clearSecrets(); });
    window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
    const initialError = $('error').textContent.trim();
    show('username', false);
    busy = true; controls();
    try {
      const state = await request('/api/auth/login/state');
      apply(state, {focus:false});
      if (initialError) $('error').textContent = initialError;
    } catch (error) { $('error').textContent = error.message; }
    finally { busy = step === 'done'; controls(); }
    if (!busy) focusCurrent();
    if (step === 'username') autofill().catch(() => {});
  }
  if (document.readyState !== 'complete') document.addEventListener('DOMContentLoaded', start, {once:true});
  else start();
})();
