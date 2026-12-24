(() => {
  const form = document.getElementById('account-finance-form');
  if (!form) return;
  const node = id => document.getElementById(id);
  const t = value => window.SiteLanguage?.t(value) || value;
  const student = node('profile-student'), card = node('profile-card'), bank = node('profile-bank');
  const reveal = node('profile-card-reveal'), leave = node('profile-leave-dialog');
  let secretAbort;
  let saved, editing = false, cardChanged = false, busy = false, loading = false, revealed = false, revealSequence = 0, readOnly = false, leavePromise;
  function dirty() { return Boolean(editing && saved && (student.value !== saved.student_number || bank.value !== saved.bank_name || cardChanged)); }
  function status(message = '', error = false) { node('profile-status').textContent = t(message); node('profile-status').dataset.error = String(error); }
  function controls() {
    const locked = busy || loading || readOnly || !saved?.editable || !editing;
    form.hidden = !editing;
    node('profile-finance-summary').hidden = editing || readOnly || !saved;
    node('profile-edit').hidden = editing || readOnly || !saved?.editable;
    node('profile-edit').disabled = busy || loading;
    node('profile-fields').disabled = locked;
    node('profile-save').disabled = locked || !dirty();
    node('profile-reset').disabled = locked;
    node('profile-card-clear').hidden = !saved?.has_bank_card && !card.value && !cardChanged;
    reveal.hidden = !saved?.has_bank_card || readOnly;
    reveal.disabled = busy || loading || readOnly || editing || !saved?.has_bank_card;
  }
  function hideCard() {
    secretAbort?.abort();
    revealSequence++; revealed = false;
    reveal.setAttribute('aria-pressed', 'false'); reveal.setAttribute('aria-label', t('显示银行卡号')); reveal.title = t('显示银行卡号');
    node('profile-card-view').textContent = saved?.bank_card_masked || t('未填写');
  }
  function savedTime() {
    node('profile-saved-at').textContent = saved?.updated_at ? `${t('上次保存')} ${new Date(saved.updated_at).toLocaleString(document.documentElement.lang || 'zh-CN', {hour12:false})}` : '';
  }
  document.addEventListener('site:language', savedTime);
  function fill(finance) {
    saved = {student_number:'', bank_name:'', ...finance}; editing = false; cardChanged = false; card.value = ''; hideCard();
    student.value = saved.student_number; bank.value = saved.bank_name;
    node('profile-student-view').toggleAttribute('data-i18n-skip', Boolean(saved.student_number));
    node('profile-bank-view').toggleAttribute('data-i18n-skip', Boolean(saved.bank_name));
    node('profile-student-view').textContent = saved.student_number || t('未填写');
    node('profile-bank-view').textContent = saved.bank_name || t('未填写');
    card.placeholder = t(saved.has_bank_card ? '已保存，留空不更改' : '填写银行卡号');
    node('profile-card-hint').textContent = saved.bank_card_masked || t('未填写');
    savedTime();
    controls();
  }
  async function request(url, options = {}) {
    if (window.SiteSecurity?.requestJSON) return window.SiteSecurity.requestJSON(url, options);
    const response = await fetch(url, {cache:'no-store', ...options});
    const data = await response.json();
    if (!response.ok) throw Object.assign(new Error(data.detail || '请求失败，请重试'), {status:response.status});
    return data;
  }
  async function confirmIdentity(purpose, message, options = {}) {
    if (window.SiteSecurity.confirmIdentity) return window.SiteSecurity.confirmIdentity(purpose, message, options);
    const password = await window.SiteSecurity.confirmPassword(message, options);
    return password === null ? null : {current_password:password};
  }
  async function load() {
    loading = true; controls(); node('profile-retry').hidden = true; status('正在加载账户信息…');
    try {
      const data = await request('/api/auth/profile');
      const roles = {user:'用户', manager:'普通管理员', finance_manager:'财务管理员', admin:'admin'};
      node('profile-username').textContent = data.user.username;
      node('profile-initials').textContent = Array.from(data.user.username).slice(0, 2).join('').toUpperCase();
      node('profile-role').textContent = t(roles[data.user.role] || data.user.role);
      node('profile-groups').toggleAttribute('data-i18n-skip', Boolean(data.groups.length));
      node('profile-groups').textContent = data.groups.map(group => group.name).join('、') || t('暂未加入分组');
      readOnly = Boolean(data.read_only || data.finance.hidden);
      node('profile-read-only').hidden = !readOnly;
      node('profile-read-only').textContent = t(data.user.must_change_password ? '请先修改初始密码，再填写财务信息。' : data.user.security_limited ? '请先完成账户安全验证。' : '只读预览中不显示个人财务资料。');
      fill(readOnly ? {editable:false} : data.finance);
      status(!readOnly && !saved.editable ? '当前无法安全保存财务资料，请联系管理员' : '');
    } catch (error) { status(error.message, true); node('profile-retry').hidden = false; }
    finally { loading = false; controls(); }
  }
  for (const input of [student, bank, card]) input.addEventListener('input', () => {
    if (!editing) return;
    if (input === card) { cardChanged = Boolean(card.value.trim()); revealSequence++; node('profile-card-hint').textContent = saved.bank_card_masked || t('未填写'); }
    status(); controls();
  });
  node('profile-edit').addEventListener('click', () => {
    if (busy || loading || readOnly || !saved?.editable) return;
    fill(saved); editing = true; controls(); status(); student.focus();
  });
  reveal.addEventListener('click', async () => {
    if (busy || loading || readOnly || editing || !saved?.has_bank_card) return;
    if (revealed) { hideCard(); return; }
    const sequence = ++revealSequence;
    reveal.disabled = true;
    try {
      if (!editing && saved.has_bank_card) {
        secretAbort = new AbortController();
        const verified = await confirmIdentity('bank.reveal', '查看完整银行卡号需要再次确认身份。', {signal:secretAbort.signal});
        if (verified === null || sequence !== revealSequence) return;
        const data = await request('/api/auth/profile/bank-card', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(verified), signal:secretAbort.signal});
        if (sequence !== revealSequence) return;
        node('profile-card-view').textContent = data.bank_card_number;
      }
      revealed = true; reveal.setAttribute('aria-pressed', 'true');
      reveal.setAttribute('aria-label', t('隐藏银行卡号')); reveal.title = t('隐藏银行卡号');
    } catch (error) { status(error.message, true); }
    finally { controls(); }
  });
  node('profile-card-clear').addEventListener('click', () => {
    hideCard(); card.value = ''; cardChanged = true;
    node('profile-card-hint').textContent = t('保存后将清空银行卡号'); status(); controls(); card.focus();
  });
  node('profile-reset').addEventListener('click', () => { fill(saved); status(); });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || loading || readOnly || !saved?.editable || !editing || !dirty()) return;
    const payload = {student_number:student.value, bank_name:bank.value, revision:saved.revision};
    if (cardChanged) {
      const value = card.value.trim().replace(/[ -]/g, '');
      if (value && !/^[0-9]{12,30}$/.test(value)) { status('银行卡号须为 12–30 位数字，请勿填写网站密码。', true); card.focus(); return; }
      payload.bank_card_number = value;
    }
    busy = true; controls(); status('正在保存…');
    try {
      const verified = await confirmIdentity('profile.update', '保存财务个人信息需要再次确认身份。');
      if (verified === null) { status(); return; }
      Object.assign(payload, verified);
      const data = await request('/api/auth/profile', {method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
      fill(data.finance); status('已保存');
    } catch (error) { status(error.message, true); node('profile-retry').hidden = error.status !== 409; }
    finally { busy = false; controls(); }
  });
  async function canLeave() {
    if (window.AccountSecurity?.canLeave && !window.AccountSecurity.canLeave()) return false;
    if (busy || window.AccountDevices?.revoking()) return false;
    if (!dirty()) { hideCard(); return true; }
    if (!leavePromise) {
      leavePromise = new Promise(resolve => {
        leave.addEventListener('close', () => {
          const discard = leave.returnValue === 'discard';
          if (discard) { fill(saved); status(); }
          leavePromise = null; resolve(discard);
        }, {once:true});
        leave.returnValue = ''; leave.showModal();
      });
    }
    return leavePromise;
  }
  node('profile-keep-editing').addEventListener('click', () => leave.close('keep'));
  node('profile-discard').addEventListener('click', () => leave.close('discard'));
  node('profile-retry').addEventListener('click', async () => { if (await canLeave()) await load(); });
  window.addEventListener('beforeunload', event => { if (dirty() || busy) { event.preventDefault(); event.returnValue = ''; } });
  window.addEventListener('pagehide', () => { hideCard(); card.value = ''; cardChanged = false; });
  const page = document.querySelector('.account-page');
  const nav = page.querySelector('.account-settings-nav');
  const settings = document.documentElement.dataset.accountSecurity === 'enabled' && !window.SitePreview?.readOnly && !document.documentElement.dataset.userPreviewId;
  function selectSection(hash) {
    if (!settings) return;
    const links = [...nav.querySelectorAll('a')];
    const active = page.dataset.limited ? '#security' : links.find(link => link.hash === hash)?.hash || '#personal';
    nav.hidden = Boolean(page.dataset.limited);
    for (const link of links) {
      if (link.hash === active) link.setAttribute('aria-current','page');
      else link.removeAttribute('aria-current');
    }
    if (active !== '#finance') hideCard();
    if (active === '#security') window.AccountSecurity?.ensureLoaded();
    if (active === '#devices' && node('devices').hidden) window.AccountDevices?.refresh();
    for (const section of page.querySelectorAll('[data-account-section]')) {
      section.hidden = '#' + section.dataset.accountSection !== active;
      if (!section.hidden && (active === '#personal' || active === '#finance')) {
        section.append(node('profile-status'), node('profile-retry'));
      }
    }
  }
  function setLimited(level) {
    if (!settings) return;
    page.dataset.limited = level || '';
    selectSection(new URL(window.WorkspacePage?.url || location.href, location.href).hash);
  }
  if (settings) {
    page.classList.add('account-settings');
    page.querySelector('[data-account-section="personal"] [data-logout]').hidden = true;
    setLimited(document.documentElement.dataset.securityLimited);
    window.addEventListener('hashchange', () => {
      if (!window.WorkspacePage || location.href === window.WorkspacePage.url) selectSection(location.hash);
    });
  }
  window.AccountProfile = {canLeave, setLimited};
  const ready = load();
  if (window.WorkspacePage) {
    window.WorkspacePage.waitUntil(ready);
    let entered = false;
    window.WorkspacePage.prepare = async url => {
      if (entered && !document.body.isConnected) {
        await load();
        if (url?.hash === '#devices' && !node('devices').hidden) window.AccountDevices?.refresh();
      }
      window.WorkspacePage.url = url?.href || location.href;
      selectSection(url?.hash || '');
      entered = true;
    };
  }
})();
