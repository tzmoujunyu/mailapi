/* A preview belongs to this tab's URL, never to the administrator's session cookie. */
(() => {
  const root = document.documentElement;
  const id = root.dataset.userPreviewId;
  if (!id) return;
  const name = root.dataset.userPreviewName || id;
  const message = '只读预览：不能修改数据或获取真实凭据';
  const pages = new Set(['/', '/preview', '/admin', '/admin/access', '/test-features', '/group-console', '/account']);
  function url(input) {
    const value = new URL(input, location.href);
    if (value.origin !== location.origin || (!pages.has(value.pathname) && !value.pathname.startsWith('/api/'))) return input;
    value.searchParams.set('preview', '1');
    value.searchParams.set('user_id', id);
    return value.pathname + value.search + value.hash;
  }
  const banner = document.createElement('aside');
  banner.id = 'user-preview-banner';
  banner.className = 'user-preview-banner';
  banner.setAttribute('aria-label', '只读用户预览');
  const identity = document.createElement('strong');
  identity.textContent = '正在预览：' + name;
  const hint = document.createElement('span');
  hint.textContent = '只读 · 密码和密钥已隐藏';
  const exit = document.createElement('a');
  exit.href = '/admin/access';
  exit.dataset.previewExit = '';
  exit.textContent = '退出预览';
  banner.append(identity, hint, exit);
  document.body.classList.add('user-preview');
  document.body.prepend(banner);
  function expire() {
    hint.textContent = '预览权限已变化，请退出预览';
    document.querySelectorAll('[data-test-view]').forEach(view => { view.inert = true; view.hidden = true; });
  }
  window.SitePreview = {id, name, readOnly: true, url};
  const nativeFetch = window.fetch.bind(window);
  window.fetch = async (input, options = {}) => {
    const original = typeof input === 'string' || input instanceof URL ? input : input.url;
    const target = new URL(original, location.href);
    if (target.origin !== location.origin) return nativeFetch(input, options);
    const method = (options.method || input?.method || 'GET').toUpperCase();
    if (!['GET', 'HEAD', 'OPTIONS'].includes(method) && !(method === 'POST' && target.pathname === '/api/api2api/models')) {
      return new Response(JSON.stringify({detail: message, code: 'preview_read_only'}), {status: 403, headers: {'Content-Type': 'application/json'}});
    }
    const scoped = url(original);
    const request = typeof input === 'string' || input instanceof URL ? scoped : new Request(scoped, input);
    const response = await nativeFetch(request, options);
    if (response.status === 401) expire();
    else if ([400, 403, 404].includes(response.status) && response.clone) {
      const data = await response.clone().json().catch(() => ({}));
      if (data.code === 'preview_unavailable') expire();
    }
    return response;
  };
  // Controller modules are imported, rather than fetched by the page's fetch wrapper.
  // Their source is identical; their data requests still use the scoped wrapper above.
  const writeLabels = /^(?:新增|添加|创建|发布|申请报销|替用户提交|本账户|编辑|修改|保存|提交|删除|移除|撤销|驳回|通过|批准|再审核|停用|启用|重新授权|授权|导入|恢复|重置|识别发票|全部已读|标记已读|更换|清空|创建草稿|继续填写|create\b|add\b|edit\b|save\b|submit\b|delete\b|remove\b|revoke\b|approve\b|reject\b|enable\b|disable\b|authorize\b|import\b|restore\b|mark .*read\b)/i;
  const blocked = [
    '#header-appearance', '#add-gpt-account', '#api-new-key', '#api-create-key',
    '[data-password]', '[data-logout]', '[data-read-all]', '[data-finance-read-all]',
    '[data-operations-read-all]', '[data-codex-quota]', '[data-edit-gpt-key]',
    '[data-approve]', '[data-reject]', '[data-re-review]', '[data-review-action]',
    '[data-private-mail-provider]', '[data-key-copy]', '[data-key-toggle]', '[data-key-revoke]',
    '[data-key-edit]', '[data-key-reveal]', '[data-clear-credential]',
    '[data-copy-key]', '[data-toggle-key]', '[data-edit-key]', '[data-more-key]',
    '[data-resource-copy="coding-plan"]', '[data-resource-copy="relay-password"]',
    'input[type="file"]', '[contenteditable="true"]',
    'dialog button[type="submit"]', 'dialog input[type="submit"]',
  ].join(',');
  function forbidden(element) {
    if (element.closest('#user-preview-banner')) return false;
    if (element.hasAttribute('data-preview-disabled')) return true;
    if (element.matches('#api-log-reset,#api-model-reset')) return false;
    if (element.matches('button[role="tab"],[data-notice-tab],.site-notice-title,[data-history],[data-log-detail],[data-private-action="history"],[data-private-action="mail-history"]')) return false;
    if (element.matches(blocked)) return true;
    if (element.matches('button')) {
      const label = (element.getAttribute('aria-label') || element.title || element.textContent || '').trim().replace(/^[+＋]\s*/, '');
      if (/^(?:修改记录|重置筛选|重置过滤|清空搜索|reset filters|clear search)/i.test(label)) return false;
      if (writeLabels.test(label) || /复制.*(?:密码|密钥|验证码|2FA|连接信息)|copy.*(?:password|key|code|credential|connection)|导出.*授权|下载.*auth\.json|切换语言/i.test(label)) return true;
      if (element.dataset.privateAction && !['history', 'mail-history', 'copy-login'].includes(element.dataset.privateAction)) return true;
      if (element.dataset.copyType && !['login', 'account', 'email', 'username'].includes(element.dataset.copyType)) return true;
      if (element.closest('.appearance-drawer')) return !element.matches('[data-close]');
    }
    if (element.matches('a[href]')) {
      const path = new URL(element.href, location.href).pathname;
      return /\/codex\/.*\/auth$|\/api\/codex\/.*\/auth$/.test(path);
    }
    return false;
  }
  function protect(container = document) {
    for (const link of container.querySelectorAll('a[href]')) {
      if (link.hasAttribute('data-preview-exit')) continue;
      const scoped = url(link.getAttribute('href'));
      if (scoped !== link.getAttribute('href')) link.setAttribute('href', scoped);
    }
    for (const element of container.querySelectorAll('button,a[href],input[type="file"],[contenteditable="true"],input[type="submit"]')) {
      if (!forbidden(element)) continue;
      element.dataset.previewDisabled = '';
      element.setAttribute('aria-disabled', 'true');
      element.title = message;
      if ('disabled' in element && !element.disabled) element.disabled = true;
      if (element.isContentEditable) element.contentEditable = 'false';
    }
    for (const form of container.querySelectorAll('form')) {
      if (form.id === 'console-scope') continue;
      const submit = [...form.querySelectorAll('button[type="submit"],input[type="submit"],button:not([type])')];
      if (!submit.some(forbidden)) continue;
      for (const field of form.querySelectorAll('input,textarea,select')) if (!field.disabled) field.disabled = true;
    }
  }
  document.addEventListener('click', event => {
    const element = event.target.closest('button,a[href],input[type="submit"],[data-preview-disabled]');
    if (!element) return;
    if (element.hasAttribute('data-preview-exit')) {
      event.preventDefault(); event.stopImmediatePropagation(); location.assign('/admin/access'); return;
    }
    if (element.hasAttribute('data-preview-disabled') || forbidden(element)) {
      event.preventDefault(); event.stopImmediatePropagation(); hint.textContent = message;
    }
  }, true);
  document.addEventListener('submit', event => {
    if (event.target.closest('dialog') && event.target.id !== 'console-scope') {
      event.preventDefault(); event.stopImmediatePropagation();
    }
  }, true);
  let scheduled = false, disposed = false;
  const observer = new MutationObserver(() => {
    if (scheduled) return;
    scheduled = true;
    queueMicrotask(() => { scheduled = false; if (!disposed) protect(); });
  });
  observer.observe(document.body, {childList: true, subtree: true, attributes: true, attributeFilter: ['disabled']});
  window.addEventListener('pagehide', () => { disposed = true; observer.disconnect(); }, {once: true});
  protect();
})();
