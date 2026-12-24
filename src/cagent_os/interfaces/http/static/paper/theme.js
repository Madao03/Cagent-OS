// Run in the head, before the first paint. No account data, storage optional.
(() => {
  'use strict';
  const root = document.documentElement;
  const key = 'cagentos-paper-theme';
  const media = window.matchMedia('(prefers-color-scheme: dark)');
  const known = value => value === 'dark' || value === 'light';
  let preference;
  try { preference = localStorage.getItem(key); } catch { /* Private browsing */ }

  const sun = '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4m11.2 11.2L19 19M5 19l1.4-1.4M17.6 6.4 19 5"/>';
  const moon = '<path d="M20.7 14.1A9 9 0 0 1 9.9 3.3 9 9 0 1 0 20.7 14.1Z"/>';

  function apply() {
    const dark = known(preference) ? preference === 'dark' : media.matches;
    root.dataset.paperTheme = dark ? 'dark' : 'light';
    const zh = root.lang.startsWith('zh');
    const label = zh ? (dark ? '切换到亮色' : '切换到暗色') :
      (dark ? 'Switch to light mode' : 'Switch to dark mode');
    for (const button of document.querySelectorAll('[data-paper-toggle]')) {
      button.title = label;
      button.setAttribute('aria-label', label);
      const text = zh ? (dark ? '亮色' : '暗色') : (dark ? 'Light' : 'Dark');
      button.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
        (dark ? sun : moon) + '</svg><span>' + text + '</span>';
    }
  }
  apply();
  document.addEventListener('DOMContentLoaded', apply, {once: true});
  document.addEventListener('click', event => {
    if (!event.target.closest('[data-paper-toggle]')) return;
    preference = root.dataset.paperTheme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem(key, preference); } catch { /* Use the in-memory choice */ }
    apply();
  });
  new MutationObserver(apply).observe(root, {attributes:true, attributeFilter:['lang']});
  media.addEventListener('change', apply);
  window.addEventListener('storage', event => {
    if (event.key !== key && event.key !== null) return;
    preference = event.newValue;
    apply();
  });
})();
