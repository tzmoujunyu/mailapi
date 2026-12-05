(() => {
  const form = document.getElementById('console-scope');
  if (!form) return;
  const select = document.getElementById('console-scope-select');
  select.addEventListener('change', async () => {
    const url = new URL('/admin', location.href);
    if (select.value) url.searchParams.set('group_id', select.value);
    if (window.TestNavigation) {
      await window.TestNavigation.navigate(url);
      select.value = form.dataset.groupId;
    } else form.requestSubmit();
  });
})();
