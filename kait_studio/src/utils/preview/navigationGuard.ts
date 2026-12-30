/**
 * Preview Navigation Guard
 *
 * Keeps artifact previews mounted when users click links, submit forms,
 * or try to trigger hard navigations from inside preview runtimes.
 */

function normalizePreviewId(previewId?: string | null): string {
  if (typeof previewId !== 'string') return ''
  const trimmed = previewId.trim()
  return trimmed
}

export function buildPreviewNavigationGuardSource(previewId?: string | null): string {
  const serializedPreviewId = JSON.stringify(normalizePreviewId(previewId))

  return `
(function () {
  if (typeof window === 'undefined' || typeof document === 'undefined') return;

  const previewWindow = window;
  const previewId = ${serializedPreviewId};
  if (previewWindow.__KAIT_PREVIEW_NAVIGATION_GUARD_INSTALLED__) return;
  previewWindow.__KAIT_PREVIEW_NAVIGATION_GUARD_INSTALLED__ = true;

  function postNavigation(url) {
    if (typeof url !== 'string') return;
    const trimmed = url.trim();
    if (!trimmed) return;
    try {
      window.parent.postMessage({
        type: 'artifact-navigation',
        url: trimmed,
        previewId: previewId || undefined,
        timestamp: Date.now()
      }, '*');
    } catch (error) { }
  }

  function isModifiedPrimaryClick(event) {
    return event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey;
  }

  document.addEventListener('click', function (event) {
    if (isModifiedPrimaryClick(event)) return;
    const target = event.target;
    if (!(target instanceof Element)) return;
    const anchor = target.closest('a[href]');
    if (!(anchor instanceof HTMLAnchorElement)) return;

    const rawHref = anchor.getAttribute('href') || '';
    if (!rawHref || rawHref.startsWith('#') || /^javascript:/i.test(rawHref)) return;

    const resolvedHref = anchor.href;
    if (!resolvedHref) return;

    event.preventDefault();
    postNavigation(resolvedHref);
  });

  document.addEventListener('submit', function (event) {
    if (event.defaultPrevented) return;
    if (!(event.target instanceof HTMLFormElement)) return;
    event.preventDefault();
    const action = event.target.getAttribute('action') || event.target.action || '';
    postNavigation(action);
    console.warn('[Preview] Blocked native form submission to keep artifact preview mounted.');
  });

  const originalSubmit = HTMLFormElement.prototype.submit;
  if (typeof originalSubmit === 'function') {
    HTMLFormElement.prototype.submit = function () {
      const action = this.getAttribute('action') || this.action || '';
      postNavigation(action);
      console.warn('[Preview] Blocked programmatic form submission to keep artifact preview mounted.');
    };
  }

  const originalOpen = window.open;
  if (typeof originalOpen === 'function') {
    window.open = function (url, target, features) {
      if (typeof url === 'string' && url.trim()) {
        postNavigation(url);
        return null;
      }
      return originalOpen.call(window, url, target, features);
    };
  }

  function installHistoryMethodGuard(methodName) {
    const historyObject = previewWindow.history;
    if (!historyObject) return;
    const originalMethod = historyObject[methodName];
    if (typeof originalMethod !== 'function') return;

    historyObject[methodName] = function (state, title, url) {
      if (arguments.length < 3) {
        return originalMethod.call(historyObject, state, title);
      }

      try {
        return originalMethod.call(historyObject, state, title, url);
      } catch (error) {
        const isSecurityError = error && typeof error === 'object' && error.name === 'SecurityError';
        const isOpaqueSrcdoc = previewWindow.location
          && previewWindow.location.origin === 'null'
          && previewWindow.location.href === 'about:srcdoc';
        if (!isSecurityError || !isOpaqueSrcdoc) throw error;

        console.warn('[Preview] Ignored a history URL update that is not permitted inside an opaque srcDoc sandbox.');
        return originalMethod.call(historyObject, state, title);
      }
    };
  }

  try {
    installHistoryMethodGuard('pushState');
    installHistoryMethodGuard('replaceState');
  } catch (error) { }

  try {
    const originalAssign = window.location.assign.bind(window.location);
    window.location.assign = function (url) {
      if (typeof url === 'string' && url.trim()) {
        postNavigation(url);
        return;
      }
      originalAssign(url);
    };
  } catch (error) { }

  try {
    const originalReplace = window.location.replace.bind(window.location);
    window.location.replace = function (url) {
      if (typeof url === 'string' && url.trim()) {
        postNavigation(url);
        return;
      }
      originalReplace(url);
    };
  } catch (error) { }
})();
`.trim()
}

export function buildPreviewNavigationGuardScript(previewId?: string | null): string {
  return `<script>\n${buildPreviewNavigationGuardSource(previewId)}\n</script>\n`
}

export function injectPreviewNavigationGuardHtml(html: string, previewId?: string | null): string {
  if (!html) {
    return buildPreviewNavigationGuardScript(previewId)
  }

  if (html.includes('artifact-navigation') || html.includes('__KAIT_PREVIEW_NAVIGATION_GUARD_INSTALLED__')) {
    return html
  }

  const script = buildPreviewNavigationGuardScript(previewId)
  if (html.includes('</head>')) {
    return html.replace('</head>', `${script}</head>`)
  }

  return `${script}${html}`
}

export const PREVIEW_NAVIGATION_GUARD_SCRIPT = buildPreviewNavigationGuardScript()
