(() => {
  const root = document.documentElement;
  const catalog = window.MILVLG_EN;
  const reverse = new Map();
  for (const [source, translated] of Object.entries(catalog)) if (!reverse.has(translated)) reverse.set(translated, source);
  const remembered = new WeakMap();
  const attributes = new WeakMap();
  let language = root.dataset.interfaceLanguage === 'en' ? 'en' : 'zh-CN';
  if (!root.dataset.themeAccount) {
    try { language = localStorage.getItem('milvlg.signin.language') === 'en' ? 'en' : language; } catch {}
  }
  const templates = [
    [/^剩余 (\d+) 个恢复码。只在生成时显示，请离线妥善保存。重新生成会让旧码全部失效。$/, n => n + (n === '1' ? ' recovery code left.' : ' recovery codes left.') + ' Codes are shown only once. Store them offline. Generating new codes invalidates the old ones.'],
    [/^(最近使用|登录时间|最近活动|上次保存) (.+)$/, (label, date) => t(label) + ' ' + date],
    [/^移除 (.+)$/, name => 'Remove ' + name],
    [/^退出 (.+)（登录时间 (.+)）$/, (device, date) => 'Sign out ' + t(device) + ' (signed in ' + date + ')'],
    [/^确认退出 (.+)（登录时间 (.+)）？其他登录将保留。$/, (device, date) => 'Sign out ' + t(device) + ' (signed in ' + date + ')? Other sessions will stay active.'],
    [/^浏览器未知 · (.+)$/, os => 'Unknown browser · ' + t(os)],
    [/^(.+) · 系统未知$/, browser => browser + ' · Unknown operating system'],
    [/^已退出 (\d+) 个登录，当前登录已保留。$/, n => 'Signed out of ' + n + (n === '1' ? ' session.' : ' sessions.') + ' This session is still active.'],
    [/^确认已人工核验 (.+) 的身份，并重置此用户的全部验证方式。$/, name => 'Confirm that you verified the identity of ' + name + ' and want to reset all their verification methods.'],
    [/^当前网址与通行密钥域名不一致。请通过 (.+) 重新登录后添加，不能用 127\.0\.0\.1 替代 localhost。$/, origin => 'This address does not match the passkey domain. Sign in again at ' + origin + ' to add a passkey. Use localhost instead of 127.0.0.1.'],
    [/^通行密钥域名校验失败。请通过 (.+) 登录，不要用 IP 地址替代。地址正确时，请使用完整版本的 Chrome、Edge 或 Safari。$/, origin => 'Passkey domain check failed. Sign in at ' + t(origin) + ' using the domain name. If the address is correct, use the full version of Chrome, Edge or Safari.'],
    [/^(验证|查询)过于频繁，请 (\d+) 秒后[重再]试$/, (_, seconds) => 'Too many attempts. Try again in ' + seconds + ' seconds.'],
    [/^登录请求暂时受限，请在 (\d+) 秒后重试。$/, seconds => 'Sign-in temporarily limited. Try again in ' + seconds + ' seconds.'],
    [/^排查编号：(.+)$/, id => 'Reference: ' + id],
    [/^((?:\d+–\d+ \/ )?\d+) 个账户$/, n => n + (n === '1' ? ' account' : ' accounts')],
    [/^(\d+) 个$/, n => n],
    [/^(\d+) 张发票$/, n => n + (n === '1' ? ' invoice' : ' invoices')],
    [/^发票 (\d+) · 中国普通发票信息$/, n => 'Invoice ' + n + ' · ' + t('中国普通发票信息')],
    [/^(发票|支付记录|备注图片|放大备注图片|移除备注图片|移除发票|移除支付记录) (\d+)$/, (label, n) => t(label) + ' ' + n],
    [/^＋ 添加图片 · (\d+\/\d+)$/, count => t('＋ 添加图片') + ' · ' + count],
    [/^(\d+\/\d+) 张已查验$/, count => count + ' verified'],
    [/^已选择 (\d+) \/ 200 · 找到 (\d+) 个模型$/, (count, found) => count + ' / 200 selected · Models found: ' + found],
    [/^接入所选 (\d+) 个模型$/, count => 'Connect selected models (' + count + ')'],
    [/^已接入：新增 (\d+) · 更新 (\d+) · 保留 (\d+)$/, (added, updated, kept) => 'Connected · Added: ' + added + ' · Updated: ' + updated + ' · Kept: ' + kept],
    [/^已获取 (\d+) 个模型 · 尚未执行模型调用$/, count => 'Models retrieved: ' + count + ' · No model calls made'],
    [/^已添加 (\d+) 把 Key · 跳过重复 (\d+) 把；下一步点击“获取模型 \/ 批量接入”。$/, (count, duplicates) => 'Keys added: ' + count + ' · Duplicates skipped: ' + duplicates + '. Next, select “' + t('获取模型 / 批量接入') + '”.'],
    [/^请登录对应的 Codex 账号：(.+)$/, email => 'Sign in to the matching Codex account: ' + email],
    [/^关联的 Codex 授权：(.+)。修改登录账号会保留现有授权，请核对账号和工作区是否对应。$/, linked => 'Linked Codex authorizations: ' + linked.replace(/工作区 /g, 'Workspace ') + '. Changing the login keeps these authorizations. Check that the account and workspace match.'],
    [/^已选择 (\d+) 个邮箱$/, count => 'Mailboxes selected: ' + count],
    [/^确认从当前小组移除邮箱 (.+)？将停止监听并解除本组 GPT 账号的邮箱关联。$/, email => 'Remove ' + email + ' from this group? This will stop monitoring and unlink the mailbox from this group’s GPT accounts.'],
    [/^确认删除当前小组的 GPT 账号 (.+)、登录信息、Codex 授权和修改记录？关联邮箱会保留。$/, account => 'Delete ' + account + ' from this group, including its login details, Codex authorization and change history? Linked mailboxes will be kept.'],
    [/^删除网站账户“(.+)”？其登录会话和分组成员身份将一并移除。$/, name => 'Delete the website account “' + name + '”? This also removes its sessions and group memberships.'],
    [/^匹配 (\d+) \/ (\d+) · 已选 (\d+) \/ (\d+) 个分组$/, (shown, size, selected, total) => shown + ' / ' + size + ' matches · ' + selected + ' / ' + total + ' groups selected'],
    [/^上限 (.+)$/, limit => 'Limit: ' + t(limit)],
    [/^输入 ([>≤]) ([\d,]+)$/, (op, count) => 'Input ' + op + ' ' + count],
    [/^([\d,]+) < 输入 ≤ ([\d,]+)$/, (low, high) => low + ' < Input ≤ ' + high],
    [/^(¥[\d,.]+) \/ 次$/, price => price + ' / request'],
    [/^([\d,.]+) 元$/, amount => '¥' + amount],
    [/^不限 Token$/, () => 'Unlimited tokens'],
    [/^(\d+) 条费用待核对$/, n => 'Costs pending review: ' + n],
    [/^(.+) · 北京时间月度周期 · 进行中 (\d+) · 结算待核 (\d+)$/, (date, active, pending) => date + ' · Beijing time · Active: ' + active + ' · Pending settlement: ' + pending],
    [/^内部计量累计 (.+) Token · 已计价 (.+)；待核对 (.+) 条。删除密钥不影响统计；启用前的历史用量保留在总览，费用不按新价格回填。$/, (tokens, cost, pending) => 'Metered to date: ' + tokens + ' tokens · Priced: ' + t(cost) + ' · Pending review: ' + pending + '. Deleting keys preserves your totals. Earlier usage stays in the overview without retroactive pricing.'],
    [/^(账户月度使用上限|模型报价|计价记录) · (.+)$/, (label, name) => t(label) + ' · ' + name],
    [/^(.+) (人民币|Token)使用情况$/, (name, unit) => name + ' · ' + (unit === '人民币' ? 'CNY' : 'Token') + ' usage'],
    [/^([\d,]+) 条 · (\d+ \/ \d+)$/, (count, page) => count + ' records · ' + page],
    [/^(已续用原授权链接。)?链接剩余 (?:(\d+) 分 )?(\d+) 秒。有效期内可关闭后重开同一账号，提交原返回链接；重新获取将作废旧链接。$/, (resumed, minutes, seconds) => (resumed ? t(resumed) + ' ' : '') + 'Link expires in ' + (minutes ? minutes + 'm ' : '') + seconds + 's. You can reopen this account and submit the callback URL before expiry. Requesting a new link invalidates the previous one.'],
    [/^(原重置时间：|重置时间：)(.+)$/, (label, date) => t(label) + ' ' + date],
    [/^采集于 (.+)$/, date => 'Recorded ' + t(date)],
    [/^(.+)剩余比例$/, label => t(label) + ' remaining'],
    [/^(.+) (周期结束|重置)$/, (date, event) => (event === '重置' ? 'Resets ' : 'Period ends ') + date],
    [/^(授权记录到期|(?:手填)?订阅(?:到期|开通))：(.+) \((.+)\)$/, (source, date, status) => t(source) + ': ' + date + ' (' + t(status) + ')'],
    [/^(手填到期日|手填开通日)计算到期：(.+)$/, (source, date) => t(source) + ' · Calculated expiry: ' + date],
    [/^(授权文件 ID Token（到期日）.*?)；此日期来自授权记录，不代表实时订阅查验。$/, source => t(source) + '. This date comes from the saved authorization record. The live subscription has not been checked.'],
    [/^(授权文件 ID Token（到期日）.*?)：(.+)；上次核对：(.+)$/, (source, date, last) => t(source) + ': ' + date + ' · Last checked: ' + t(last)],
    [/^授权上次核对：([^；]+)；(.+)，(.+)$/, (date, reason, action) => 'Authorization last checked: ' + t(date) + ' · ' + t(reason) + ' · ' + t(action)],
    [/^(\d+) 把 API Key · (\d+) 个模型$/, (keys, models) => `${keys} API keys · ${models} models`],
    [/^(启用|停用) · (\d+) 个模型$/, (state, models) => `${t(state)} · ${models} models`],
    [/^输入 ¥(.+) · 输出 ¥(.+) \/ 百万 Token$/, (input, output) => `Input ¥${input} · Output ¥${output} / million tokens`],
    [/^查看全部 (\d+) 位成员$/, n => `View all ${n} members`],
    [/^确认删除 Coding Plan“(.+)”吗？$/, name => `Delete Coding Plan “${name}”?`],
    [/^确认删除中转站账号“(.+)”吗？$/, name => `Delete relay account “${name}”?`],
    [/^确认删除收件设置“(.+)”吗？$/, name => `Delete mail rule “${name}”?`],
    [/^确认删除 (.+) 的 (2FA 密钥|GPT 密码)吗？$/, (name, field) => `Delete the ${t(field)} for ${name}?`],
    [/^确认删除 GPT 账号 (.+)、登录信息及其 Codex 授权？关联的邮箱仍可在邮箱池中管理。$/, name => `Delete GPT account ${name}, its login details and Codex authorization? Linked mailboxes remain in the mail pool.`],
    [/^删除提示「(.+)」？$/, title => `Delete tip “${title}”?`],
    [/^将网站保存的「(.+)」恢复到这次修改前？$/, field => `Restore “${t(field)}” to its value before this change?`],
    [/^删除分组“(.+)”？成员通过此分组获得的资源权限将立即取消。$/, name => `Delete group “${name}”? Its members will immediately lose the resource access granted by this group.`],
    [/^已匹配 (\d+) 个账户，并标记为需修改密码。$/, n => `${n} matching accounts marked for a password change.`],

    [/^组(\d+)$/, n => `Group ${n}`],
    [/^(.+) · (\d+)$/, (label, n) => `${t(label)} · ${n}`],
    [/^编辑账户 · (.+)$/, name => `Edit account · ${name}`],
    [/^编辑(?:小组|分组) · (.+)$/, name => `Edit group · ${name}`],
    [/^编辑小组、成员与资源 · (.+)$/, name => `Edit group, members and resources · ${name}`],
    [/^删除分组 · (.+)$/, name => `Delete group · ${name}`],
    [/^向 (.+) 添加小组$/, name => `Add a group to ${name}`],
    [/^编辑 (.+)$/, name => `Edit ${name}`],
    [/^删除 (.+)$/, name => `Delete ${name}`],
    [/^创建(?:小组|分组)$/, () => 'Create group'],
    [/^共 (\d+) 项匹配，可点击下方模块查看$/, n => `${n} matches. Select a section below.`],
    [/^匹配 (\d+) \/ (\d+) 个资源$/, (n, total) => `${n} of ${total} resources match`],
    [/^共 (\d+) 个资源$/, n => `${n} resources`],
    [/^已选 (\d+) \/ (\d+) 个分组$/, (n, total) => `${n} of ${total} groups selected`],
    [/^已添加 (\d+) 个账户$/, n => `${n} accounts added`],
    [/^新 Key（只显示一次）：(.+)$/, key => `New key (shown once): ${key}`],
    [/^请求 (\d+) 次 · 输入 (\d+) · 输出 (\d+) · 总计 (\d+) Token$/, (n, input, output, total) => `${n} requests · ${input} input · ${output} output · ${total} tokens`],
    [/^(\d+)天$/, n => `${n} days`],
    [/^(\d+)min后刷新$/, n => `Refresh in ${n} min`],
    [/^更新于 (.+)$/, date => 'Updated ' + t(date)],
    [/^订阅到期：(.+)$/, value => `Subscription expiry: ${value}`],
    [/^订阅开通：(.+)$/, value => `Subscription start: ${value}`],
    [/^授权上次核对：(.+)$/, value => 'Authorization last checked: ' + t(value)],
    [/^当前：(.+)，点击切换为(.+)$/, (current, next) => `Current: ${t(current)}. Switch to ${t(next)}`],
    [/^当前：(.+)$/, current => `Current: ${t(current)}`],
    [/^点击切换为(.+)$/, next => `Switch to ${t(next)}`],
    [/^账户菜单：(.+)$/, name => `Account menu: ${name}`],
  ];
  function t(text) {
    if (language !== 'en') return reverse.get(text) || text;
    if (Object.hasOwn(catalog, text)) return catalog[text];
    if (typeof text !== 'string' || !/\p{Script=Han}/u.test(text)) return text;
    for (const [pattern, replace] of templates) {
      const match = text.match(pattern);
      if (match) return replace(...match.slice(1));
    }
    return text;
  }
  const protectedContent = '[data-i18n-skip],script,style,code,pre,[contenteditable],.tiptap,.codex-tip-content,.codex-tip-article,#codex-tip-detail-title,.resource-name,.account-email,.tree-account-name,[data-identity],[data-groups],[data-username],#new-api-key';
  function protectedNode(element) {
    if (element.closest(protectedContent)) return true;
    if (!element.closest('button:not(.matrix-edit),[data-ui-text]') && element.closest('.option > span,.mailbox-option strong,.mailbox-option .muted,.tree-item-sub,.matrix-members,.matrix-account,.activity-list,#api-key-list')) return true;
    if (element.closest('datalist')) return true;
    if (element.matches('option:not([data-ui-text])') && element.value && !['user','manager','admin','gmail','outlook','code','link','auto','all','any','contains','not_contains','regex','exact','domain','subject','body','sender'].includes(element.value)) return true;
    if (element.closest('tbody') && !element.closest('button:not(.matrix-edit),.btn,[data-ui-text],.status-pill,.status-tag,.plan-pill,.expiry-tag,.matrix-add-label,.subscription-time,.status-good,.status-warn,.status-bad,.good,.warn,.bad,.plan,.quota-meter,.account-main + .muted,.account-line + .muted') && !element.closest('td[colspan]')) return true;
    return false;
  }
  function translateText(node) {
    const element = node.parentElement;
    if (!element || protectedNode(element) || !node.data.trim()) return;
    let saved = remembered.get(node);
    if (!saved || saved.rendered !== node.data) saved = {source: node.data, rendered: node.data};
    const core = saved.source.trim();
    saved.rendered = saved.source.replace(core, () => t(core));
    remembered.set(node, saved);
    if (node.data !== saved.rendered) node.data = saved.rendered;
  }
  function translateAttributes(element) {
    if (element.closest('[data-i18n-skip]') && !element.hasAttribute('data-ui-text')) return;
    const saved = attributes.get(element) || {};
    for (const key of ['title', 'placeholder', 'aria-label', 'alt']) {
      if (!element.hasAttribute(key)) continue;
      const value = element.getAttribute(key);
      if (!saved[key] || saved[key].rendered !== value) saved[key] = {source: value, rendered: value};
      saved[key].rendered = t(saved[key].source);
      if (value !== saved[key].rendered) element.setAttribute(key, saved[key].rendered);
    }
    attributes.set(element, saved);
  }
  function scan(node) {
    if (node.nodeType === Node.TEXT_NODE) return translateText(node);
    if (node.nodeType !== Node.ELEMENT_NODE && node.nodeType !== Node.DOCUMENT_NODE) return;
    if (node.nodeType === Node.ELEMENT_NODE) translateAttributes(node);
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    let current;
    while ((current = walker.nextNode())) {
      if (current.nodeType === Node.TEXT_NODE) translateText(current);
      else translateAttributes(current);
    }
  }
  function apply(value) {
    language = value === 'en' ? 'en' : 'zh-CN';
    root.lang = language;
    root.dataset.interfaceLanguage = language;
    scan(document);
    document.dispatchEvent(new CustomEvent('site:language', {detail: {language}}));
  }
  async function set(value) {
    const previous = language;
    apply(value);
    try {
      if (root.dataset.themeAccount) {
        const response = await fetch('/api/test-ui/preferences', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({language})});
        if (!response.ok) throw new Error('语言保存失败，请重试');
      }
      try { localStorage.setItem('milvlg.signin.language', language); } catch {}
    } catch (error) { apply(previous); throw error; }
  }
  function mount(holder) {
    const control = document.createElement('div');
    control.className = 'site-language';
    control.innerHTML = '<button type="button" class="header-icon" aria-label="切换语言" aria-expanded="false"><svg aria-hidden="true" viewBox="0 0 24 24"><use href="/static/test-navigation.svg#languages"></use></svg></button><div class="language-options" role="group" aria-label="切换语言" hidden><button type="button" data-language="zh-CN">简体中文</button><button type="button" data-language="en">English</button><p role="status"></p></div>';
    const button = control.firstElementChild, panel = control.lastElementChild;
    holder.insertBefore(control, holder.querySelector('#header-appearance'));
    function render() {
      for (const option of panel.querySelectorAll('[data-language]')) option.setAttribute('aria-pressed', String(option.dataset.language === language));
    }
    function close() { panel.hidden = true; button.setAttribute('aria-expanded', 'false'); }
    button.addEventListener('click', () => { panel.hidden = !panel.hidden; button.setAttribute('aria-expanded', String(!panel.hidden)); });
    panel.addEventListener('click', async event => {
      const option = event.target.closest('[data-language]');
      if (!option || option.disabled) return;
      const options = [...panel.querySelectorAll('button')];
      options.forEach(item => { item.disabled = true; });
      panel.querySelector('[role="status"]').textContent = '';
      try { await set(option.dataset.language); close(); }
      catch (error) { panel.querySelector('[role="status"]').textContent = t(error.message); }
      finally { options.forEach(item => { item.disabled = false; }); render(); }
    });
    document.addEventListener('click', event => { if (!control.contains(event.target)) close(); });
    control.addEventListener('keydown', event => { if (event.key === 'Escape') { close(); button.focus(); } });
    document.addEventListener('site:language', render);
    render();
  }
  window.SiteLanguage = {t, set, mount};
  for (const method of ['alert', 'confirm', 'prompt']) {
    const native = window[method].bind(window);
    window[method] = (message, ...args) => native(t(message), ...args);
  }
  const queued = new Set();
  let scheduled = false;
  const observer = new MutationObserver(records => {
    for (const record of records) {
      if (record.type === 'childList') for (const node of record.addedNodes) queued.add(node);
      else queued.add(record.target);
    }
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => {
      scheduled = false;
      const nodes = [...queued];
      queued.clear();
      for (const node of nodes) if (node.isConnected) scan(node);
    });
  });
  observer.observe(document.documentElement, {subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['title','placeholder','aria-label','alt']});
  apply(language);
  const loginControls = document.querySelector('.login-theme-header');
  if (loginControls) mount(loginControls);
})();
