// The extension's words come from _locales/<language>/messages.json (the browser picks the
// owner's language; English is the default). An element with data-i18n="key" gets the message
// as its text; data-i18n-args="a|b" passes substitutions.

export function t(key, substitutions) {
  const text = globalThis.chrome?.i18n?.getMessage?.(key, substitutions);
  return typeof text === 'string' && text ? text : key;
}

export function applyI18n(root = document) {
  for (const node of root.querySelectorAll('[data-i18n]')) {
    const args = node.dataset.i18nArgs ? node.dataset.i18nArgs.split('|') : undefined;
    node.textContent = t(node.dataset.i18n, args);
  }
}
