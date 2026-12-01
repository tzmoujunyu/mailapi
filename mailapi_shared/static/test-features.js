(() => {
  const $ = id => document.getElementById(id);
  const api = async url => {
    const response = await fetch(url,{cache:'no-store'});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
    return data;
  };
  let apiAdmin = false;
  async function load() {
    await Promise.all([
      apiController.load(),
      financeController.load().catch(error => { $('dashboard-finance').textContent = '报销记录加载失败'; $('finance-status').textContent = error.message; }),
      apiAdmin ? apiController.loadAdmin().catch(error => { $('api-key-status').textContent = error.message; }) : null,
    ]);
  }
  document.addEventListener('test:view-enter',load);
  api('/api/test-features/status').then(async status => {
    apiAdmin = ['admin','manager'].includes(status.role);
    const financeAdmin = ['admin','manager','finance_manager'].includes(status.role);
    apiController.start(apiAdmin);
    financeController.start(financeAdmin,status.username);
    await load();
  }).catch(error => { $('api-key-status').textContent = error.message; });
})();
