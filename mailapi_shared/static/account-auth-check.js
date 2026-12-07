function bindCodexLoginCheck(prefix) {
  const input = document.getElementById(`${prefix}-login`);
  const notice = document.getElementById(`${prefix}-codex-check`);
  const identity = document.getElementById(`${prefix}-codex-identity`);
  const confirmation = document.getElementById(`${prefix}-codex-confirm`);
  const acknowledgement = document.getElementById(`${prefix}-codex-ack`);
  const normalize = value => String(value || '').trim().toLowerCase();
  let account = null;

  function update() {
    const records = account?.codex || [];
    const changed = Boolean(account && normalize(input.value) !== normalize(account.login || account.email));
    const mismatch = records.some(record => record.email && normalize(record.email) !== normalize(input.value));
    notice.hidden = !records.length || (!changed && !mismatch);
    confirmation.hidden = !records.length || !changed;
    acknowledgement.required = records.length > 0 && changed;
    acknowledgement.setCustomValidity(acknowledgement.required && !acknowledgement.checked ? '请先核对关联的 Codex 授权并勾选确认。' : '');
    const linked = records.map(record => [record.email || '身份未提供', record.workspace_id ? `工作区 ${record.workspace_id}` : ''].filter(Boolean).join(' · '));
    identity.textContent = `关联的 Codex 授权：${linked.join('；')}。修改登录账号会保留现有授权，请核对账号和工作区是否对应。`;
    return acknowledgement.required;
  }

  input.addEventListener('input', () => { acknowledgement.checked = false; update(); });
  acknowledgement.addEventListener('change', update);
  return {
    open(item) { account = item; acknowledgement.checked = false; update(); },
    validate() {
      if (!update() || acknowledgement.checked) return true;
      acknowledgement.focus();
      return false;
    },
  };
}
