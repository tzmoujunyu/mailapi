// The shell lives for the session; each existing page controller mounts once.
export function createWorkspaceRouter({loadController = name => import(window.SitePreview?.url(`/api/test-ui/views/${name}.js`) || `/api/test-ui/views/${name}.js`), navigateDocument = url => location.assign(url)} = {}) {
  const initialRoot = document.querySelector('[data-test-view]');
  if (!initialRoot) return null;
  const routes = {'/': 'home', '/preview': 'home', '/admin': 'admin', '/admin/access': 'access', '/test-features': 'features', '/account': 'profile'};
  const previewUser = initialRoot.dataset.testPreviewUser || '';
  function scoped(input) {
    const url = new URL(input, location.href);
    if (previewUser && url.origin === location.origin && (routes[url.pathname] || url.pathname.startsWith('/api/'))) {
      url.searchParams.set('preview', '1'); url.searchParams.set('user_id', previewUser);
    }
    return url;
  }
  function routeFor(url) {
    const page = routes[url.pathname];
    if (url.origin !== location.origin || !page) return null;
    const preview = url.pathname === '/preview' || url.searchParams.get('preview') === '1' ? url.searchParams.get('user_id') || '' : '';
    if ((url.pathname === '/preview' || url.searchParams.has('preview')) && !preview) return null;
    if (url.searchParams.getAll('preview').length > 1 || url.searchParams.getAll('user_id').length > 1) return null;
    const params = new URLSearchParams(url.search);
    if (preview) { params.delete('preview'); params.delete('user_id'); }
    const prefix = preview ? 'preview:' + preview + ':' : '';
    if (url.pathname === '/admin') {
      if ([...params.keys()].some(key => key !== 'group_id') || params.getAll('group_id').length > 1) return null;
      return {page, preview, key: prefix + 'admin' + (params.get('group_id') ? ':' + params.get('group_id') : '')};
    }
    return params.size ? null : {page, preview, key: prefix + page};
  }
  const shellSearch = document.querySelector('.test-ui-header-search');
  const sharedStyle = document.querySelector('link[href="/static/test-ui.css"]');
  const views = new Map();
  const accountId = initialRoot.dataset.testAccountId;
  const accountRole = initialRoot.dataset.testAccountRole;
  history.scrollRestoration = 'manual';
  let current, sequence = 0, pending;
  const status = document.createElement('p');
  status.className = 'test-navigation-status';
  status.setAttribute('role', 'status');
  status.hidden = true;
  document.body.append(status);
  const translate = text => window.SiteLanguage?.t(text) || text;
  const financeEvents = new Set(['finance:changed', 'finance:notifications-changed', 'finance:open-application']);

  function createView(root, page, styles, url = location.href) {
    root.dataset.loadingLabel = translate('正在加载页面…');
    const view = {root, page, styles, search: null, active: false, mounted: false, scroll: new Map()};
    const startup = [];
    view.startup = startup;
    const documentEvents = [], windowEvents = [], intervals = new Set();
    const subscriptions = new AbortController();
    const localWindow = Object.create(null);
    localWindow.WorkspacePage = {url, waitUntil: promise => startup.push(Promise.resolve(promise))};
    localWindow.__USER_PREVIEW__ = root.hasAttribute('data-test-preview-user');
    localWindow.__PREVIEW_USER_ID__ = root.dataset.testPreviewUser || '';
    function findAll(selector) {
      return [...root.querySelectorAll(selector), ...(view.search ? view.search.matches(selector)
        ? [view.search, ...view.search.querySelectorAll(selector)] : [...view.search.querySelectorAll(selector)] : [])];
    }
    const scopedDocument = new Proxy(document, {get(target, key) {
      if (key === 'getElementById') return id => {
        const selector = '#' + CSS.escape(id);
        return root.querySelector(selector) || (view.search?.id === id ? view.search : view.search?.querySelector(selector)) || null;
      };
      if (key === 'querySelector') return selector => root.querySelector(selector)
        || (view.search?.matches(selector) ? view.search : view.search?.querySelector(selector)) || null;
      if (key === 'querySelectorAll') return findAll;
      if (key === 'body') return root;
      if (key === 'hidden') return !view.active || document.hidden;
      if (key === 'addEventListener') return (type, listener, options) => {
        if (['visibilitychange', 'scroll', 'site:language'].includes(type) || financeEvents.has(type)) {
          documentEvents.push([type, listener]);
          target.addEventListener(type, event => { if (view.active) listener(event); }, {...(typeof options === 'boolean' ? {capture: options} : options), signal: subscriptions.signal});
        } else root.addEventListener(type, listener, options);
      };
      if (key === 'dispatchEvent') return event => (financeEvents.has(event.type) ? target : root).dispatchEvent(event);
      const value = Reflect.get(target, key, target);
      return typeof value === 'function' ? value.bind(target) : value;
    }});
    const scopedWindow = new Proxy(window, {get(target, key) {
      if (key in localWindow) return localWindow[key];
      if (key === 'document') return scopedDocument;
      if (key === 'addEventListener') return (type, listener, options) => {
        windowEvents.push([type, listener]);
        target.addEventListener(type, event => { if (view.active) listener(event); }, {...(typeof options === 'boolean' ? {capture: options} : options), signal: subscriptions.signal});
      };
      if (key === 'scrollTo') return (...args) => { if (view.active && root.isConnected) target.scrollTo(...args); };
      const value = Reflect.get(target, key, target);
      return ['matchMedia', 'getComputedStyle'].includes(key) ? value.bind(target) : value;
    }, set(target, key, value) { localWindow[key] = value; return true; }});
    view.context = {
      document: scopedDocument, window: scopedWindow,
      ResizeObserver: class extends window.ResizeObserver {
        constructor(callback) { super((entries, observer) => { if (view.active && root.isConnected) callback(entries, observer); }); }
      },
      setInterval(callback, delay, ...args) {
        const id = window.setInterval(() => { if (view.active && !document.hidden) callback(...args); }, delay);
        intervals.add(id);
        return id;
      },
      clearInterval(id) { intervals.delete(id); window.clearInterval(id); },
    };
    view.resume = (hashChanged, returned) => {
      for (const [type, listener] of windowEvents) {
        if (type === 'hashchange') listener(new HashChangeEvent('hashchange'));
        else if (type === 'focus' && !hashChanged && returned) listener(new Event('focus'));
      }
      if (!hashChanged && returned) for (const [type, listener] of documentEvents) {
        if (type === 'visibilitychange') listener(new Event(type));
      }
      if (!hashChanged && returned) root.dispatchEvent(new CustomEvent('test:view-enter'));
    };
    view.dispose = () => { view.active = false; subscriptions.abort(); for (const id of intervals) window.clearInterval(id); };
    return view;
  }

  async function mount(view) {
    const controller = view.controller || await loadController(view.page);
    await controller.mount(view.context);
    await Promise.all(view.startup);
    await window.TestUI?.enhanceResources(view.root);
    // The editor is the only lazy, page-bound script. Vendor libraries keep their
    // normal loader, while the editor receives the console's own DOM scope.
    const performance = view.context.window.PagePerformance;
    if (performance) {
      const loadScript = performance.loadScript;
      let editor;
      performance.loadScript = source => source === '/static/codex-tip-editor.js'
        ? (editor ||= loadController('editor').then(module => module.mount(view.context)))
        : loadScript(source);
    }
    view.mounted = true;
  }

  function reveal(view) {
    view.root.removeAttribute('data-test-loading');
    view.root.removeAttribute('aria-busy');
  }

  function moveSearch(view) {
    view.search ||= view.root.querySelector('.workspace-search, .management-search');
    if (view.search) shellSearch.append(view.search);
  }

  function enableStyles(view, enabled) {
    view.styles.forEach(style => { style.media = enabled ? (style.dataset.originalMedia || '') : 'not all'; });
  }

  async function loadStyles(styles) {
    await Promise.all(styles.map(style => new Promise((resolve, reject) => {
      style.dataset.originalMedia = style.media || '';
      style.media = 'not all';
      if (style.tagName === 'LINK') {
        style.onload = resolve;
        style.onerror = () => reject(new Error('页面加载失败，请重试'));
      }
      document.head.insertBefore(style, sharedStyle);
      if (style.tagName !== 'LINK') resolve();
    })));
  }

  function activate(view, url, {push = true, restore = false} = {}) {
    const previous = current;
    const sameView = previous === view;
    const scrollKey = value => value.pathname + value.search + (value.hash || (value.pathname === '/test-features' ? '#view-overview' : ''));
    if (previous?.url) previous.scroll.set(scrollKey(new URL(previous.url)), window.scrollY);
    if (previous && previous.url !== url.href) {
      previous.active = false;
      // This also covers finance/API tabs inside the same cached controller.
      previous.root.querySelectorAll('dialog[open]').forEach(dialog => dialog.close());
    }
    if (!sameView && previous) {
      previous.active = false;
      if (previous.search) previous.root.append(previous.search);
      previous.root.remove();
      enableStyles(previous, false);
    }
    if (!sameView) {
      enableStyles(view, true);
      document.body.classList.remove('home-page', 'test-ui-home', 'test-ui-features', 'test-ui-access', 'test-ui-admin', 'test-ui-profile');
      document.body.classList.add('test-ui-' + view.page);
      if (view.page === 'home') document.body.classList.add('home-page');
      document.body.append(view.root);
      moveSearch(view);
    }
    current = view;
    reveal(view);
    view.active = true;
    document.title = view.title;
    if (push && url.href !== location.href) history.pushState(null, '', url);
    view.url = url.href;
    if (view.mounted) view.resume(sameView, view.entered);
    view.entered = true;
    window.scrollTo({top: view.scroll.get(scrollKey(url)) ?? 0, behavior: 'instant'});
    const anchor = url.hash && !url.hash.startsWith('#view-')
      ? view.root.querySelector(`[id="${CSS.escape(decodeURIComponent(url.hash.slice(1)))}"]`) : null;
    if (anchor && !restore) anchor.scrollIntoView({block: 'start'});
    window.dispatchEvent(new CustomEvent('test:navigation'));
  }

  async function mayLeave(url, push) {
    const local = current.context.window;
    if(url.href!==current.url) for (const editor of [window.SiteAnnouncementEditor,local.FinanceAnnouncementEditor,local.FinanceDrafts,local.CodexTipEditor,local.ApiOperationsView,local.ConsolePrivate,local.AccountProfile]) {
      if(editor?.canLeave && !await editor.canLeave()) {
        if(!push)history.replaceState(null,'',current.url);
        return false;
      }
    }
    return true;
  }

  async function navigate(input, {push = true, restore = false} = {}) {
    const url = push ? scoped(input) : new URL(input, location.href);
    const route = routeFor(url);
    if (!route) return false;
    if (!await mayLeave(url, push)) return true;
    if ((route.preview || '') !== previewUser) { navigateDocument(url.href); return true; }
    const {page, key} = route;
    const token = ++sequence;
    pending?.abort();
    pending = new AbortController();
    status.hidden = true;
    current.root.setAttribute('aria-busy', 'true');
    const openDialogs = new Set(document.querySelectorAll('dialog[open]'));
    const edits = new AbortController();
    let edited = false;
    for (const type of ['input','change']) document.addEventListener(type, () => { edited = true; }, {signal:edits.signal});
    const progress = setTimeout(() => {
      if (token === sequence) { status.textContent = translate('正在加载…'); status.hidden = false; }
    }, 150);
    try {
      let view = views.get(key);
      // Keep the same session check, but overlap independent HTML/code transfers.
      const documentRequest = !view ? fetch(url.pathname + url.search, {cache: 'no-store', signal: pending.signal}) : null;
      const controllerRequest = !view ? loadController(page) : null;
      documentRequest?.catch(() => {});
      controllerRequest?.catch(() => {});
      const sessionUrl = scoped('/api/auth/me');
      const session = await fetch(sessionUrl.pathname + sessionUrl.search, {cache: 'no-store', signal: pending.signal});
      if (token !== sequence || window.SiteSecurity?.changingSession) return true;
      if (session.status === 401) { location.assign('/login'); return true; }
      if (!session.ok) throw new Error('页面加载失败，请重试');
      const identity = await session.json();
      if ((accountId && identity.user.id !== accountId) || (accountRole && identity.user.role !== accountRole)) {
        // A login in another tab changed the account. Do not reuse private views.
        location.assign(url.href);
        return true;
      }
      if ((previewUser && identity.preview?.user_id !== previewUser) ||
          (page === 'access' && !['admin', 'manager'].includes(identity.user.role))) {
        throw new Error('页面加载失败，请重试');
      }
      const group = url.searchParams.get('group_id') || view?.root.querySelector('#console-scope')?.dataset.groupId;
      if (page === 'admin' && group && identity.user.role !== 'admin' && !identity.groups.some(item => item.id === group)) {
        throw new Error('未找到可访问的小组');
      }
      window.dispatchEvent(new CustomEvent('test:session', {detail: identity}));
      if (current !== view) {
        if (!view) {
          const response = await documentRequest;
          if (token !== sequence || window.SiteSecurity?.changingSession) return true;
          if (new URL(response.url || url, location.href).pathname === '/login') {
            location.assign('/login');
            return true;
          }
          if (!response.ok || (response.url && new URL(response.url).pathname !== url.pathname)) {
            throw new Error('页面加载失败，请重试');
          }
          const parsed = new DOMParser().parseFromString(await response.text(), 'text/html');
          const root = parsed.querySelector(`[data-test-view="${page}"]`);
          if (!root) throw new Error('页面加载失败，请重试');
          if ((root.dataset.testPreviewUser || '') !== previewUser) throw new Error('页面加载失败，请重试');
          if (accountId && root.dataset.testAccountId !== accountId) { location.assign(url.href); return true; }
          root.querySelectorAll('script').forEach(script => script.remove());
          const styles = [...parsed.querySelectorAll('[data-test-page-style]')];
          view = createView(root, page, styles, url.href);
          view.title = parsed.title;
          // Load code before changing the content, so a failed request keeps
          // the current screen and the navigation controls usable.
          try {
            [view.controller] = await Promise.all([controllerRequest, loadStyles(styles)]);
            if (token !== sequence) { styles.forEach(style => style.remove()); return true; }
            views.set(key, view);
            view.ready = mount(view);
            await view.ready;
          } catch (error) {
            view.dispose();
            styles.forEach(style => style.remove());
            if (views.get(key) === view) views.delete(key);
            throw error;
          }
        }
      }
      await view.ready;
      if (token !== sequence) return true;
      await view.context.window.WorkspacePage.prepare?.(url);
      if (token !== sequence) return true;
      if ((edited || [...document.querySelectorAll('dialog[open]')].some(dialog => !openDialogs.has(dialog))) && !await mayLeave(url, push)) return true;
      if (token !== sequence) return true;
      activate(view, url, {push, restore});
      return true;
    } catch (error) {
      if (token !== sequence || error.name === 'AbortError') return true;
      status.textContent = translate('页面加载失败，请重试');
      status.hidden = false;
      if (!push) history.replaceState(null, '', current.url);
      return true;
    } finally {
      edits.abort();
      clearTimeout(progress);
      if (token === sequence) {
        current.root.removeAttribute('aria-busy');
        if (status.textContent === translate('正在加载…')) status.hidden = true;
        current.url = location.href;
      }
    }
  }

  const initial = createView(initialRoot, initialRoot.dataset.testView,
    [...document.querySelectorAll('[data-test-page-style]')]);
  initial.title = document.title;
  initial.url = location.href;
  initial.search = shellSearch.firstElementChild;
  views.set(routeFor(new URL(location.href))?.key || initial.page, initial);
  current = initial;
  initial.active = true;
  moveSearch(initial);
  initial.root.setAttribute('data-test-loading', '');
  initial.root.setAttribute('aria-busy', 'true');
  initial.ready = mount(initial);
  const ready = initial.ready.then(() => initial.context.window.WorkspacePage.prepare?.(new URL(initial.url))).then(() => {
    initial.entered = true;
    if (sequence === 0) reveal(initial);
  }).catch(() => {
    if (sequence !== 0) return;
    initial.root.dataset.loadingLabel = translate('页面加载失败，请刷新重试');
    status.textContent = translate('页面加载失败，请刷新重试'); status.hidden = false;
  });
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey
        || link.download || (link.target && link.target !== '_self')) return;
    const url = new URL(link.href);
    if (!routeFor(url)) return;
    event.preventDefault();
    navigate(url);
  });
  window.addEventListener('popstate', () => { navigate(location.href, {push: false, restore: true}); });
  const router = {navigate, ready, canLeave: input => mayLeave(new URL(input, location.href), true)};
  window.TestNavigation = router;
  return router;
}

createWorkspaceRouter();
