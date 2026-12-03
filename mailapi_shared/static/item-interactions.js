// Expand an existing primary action without changing secondary controls or permissions.
(() => {
  document.addEventListener('click', event => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const target = event.target.closest ? event.target : event.target.parentElement;
    const item = target?.closest('[data-item-action]');
    if (!item || target.closest('a,button,input,select,textarea,label,details,summary,[role="button"],[role="link"],[role="menu"],[contenteditable]:not([contenteditable="false"]),[data-item-ignore]')) return;
    if (document.getSelection()?.toString()) return;
    const action = [...item.querySelectorAll(item.dataset.itemAction)].find(node =>
      node.matches('button,a[href]') && !node.disabled && !node.closest('[hidden],[inert]'));
    if (!action) return;
    action.focus({preventScroll: true});
    action.click();
  });
})();
