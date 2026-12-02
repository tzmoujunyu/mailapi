(() => {
  const $ = id => document.getElementById(id);
  const api = async url => {
    const response = await fetch(url,{cache:'no-store'});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
    return data;
  };
  const loaded = new Set(), pending = new Map();
  const nameFor = url => ['finance','api2api'].includes(new URL(url,location.href).hash.slice(6))
    ? new URL(url,location.href).hash.slice(6) : 'overview';
  const roles = api('/api/test-features/status').then(status => {
    const apiAdmin = ['admin','manager'].includes(status.role);
    const financeAdmin = ['admin','manager','finance_manager'].includes(status.role);
    apiController.start(apiAdmin);
    financeController.start(financeAdmin,status.username);
  });
  async function prepare(url, force = false) {
    await roles;
    const name = nameFor(url);
    if (pending.has(name)) return pending.get(name);
    if (loaded.has(name) && !force) return;
    const loading = (async () => {
      if (name === 'api2api') await apiController.load();
      else if (name === 'finance') await financeController.load();
      else await Promise.all([apiController.load({summaryOnly:true}),financeController.load(),window.WorkspaceOverview?.load()]);
      loaded.add(name);
    })();
    pending.set(name,loading);
    try { await loading; } finally { pending.delete(name); }
  }
  const showError = error => { $('api-key-status').textContent = error.message; $('finance-status').textContent = error.message; };
  if (window.WorkspacePage) {
    window.WorkspacePage.waitUntil(roles);
    window.WorkspacePage.prepare = prepare;
  } else prepare(location.href).catch(showError);
  document.addEventListener('test:view-enter',()=>prepare(location.href,true).catch(showError));
  window.addEventListener('hashchange',()=>prepare(location.href).catch(showError));
})();
