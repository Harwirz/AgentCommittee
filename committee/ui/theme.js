// Read the local appearance preference before the first paint.
(() => {
  const key = 'agent-committee.theme';
  const root = document.documentElement;
  try {
    if (localStorage.getItem(key) === 'light') root.dataset.theme = 'light';
  } catch { /* Storage is optional. */ }

  function paint() {
    const light = root.dataset.theme === 'light';
    for (const button of document.querySelectorAll('.themeSwitch')) {
      button.title = light ? '切换到深色' : '切换到浅色';
      button.setAttribute('aria-label', button.title);
      button.innerHTML = `<svg class="i" aria-hidden="true"><use href="/assets/icons.svg#${light?'moon':'sun'}"/></svg>`;
    }
  }
  document.addEventListener('DOMContentLoaded', () => {
    paint();
    for (const button of document.querySelectorAll('.themeSwitch')) {
      button.addEventListener('click', () => {
        root.dataset.theme = root.dataset.theme === 'light' ? 'dark' : 'light';
        paint();
        try { localStorage.setItem(key, root.dataset.theme); } catch { /* Keep this tab's choice. */ }
      });
    }
  });
})();
