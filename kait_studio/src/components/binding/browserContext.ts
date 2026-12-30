import type { BrowserBindingFocusElement } from './events'

export interface BrowserRuntimeContext {
  state: Record<string, unknown>
  focusElement: BrowserBindingFocusElement | null
}

export type BrowserExecuteFn = (viewportId: string, script: string) => Promise<unknown>

export const BROWSER_RUNTIME_CONTEXT_SCRIPT = `
(function() {
  function getDeepActiveElement(root = document) {
    let el = root.activeElement;
    while (el && el.shadowRoot && el.shadowRoot.activeElement) {
      el = el.shadowRoot.activeElement;
    }
    if (el && el.tagName === 'IFRAME') {
      try {
        if (el.contentDocument && el.contentDocument.activeElement) {
          return getDeepActiveElement(el.contentDocument);
        }
      } catch (e) {}
    }
    return el;
  }

  try {
    let el = getDeepActiveElement(document);
    if (!el || el.tagName === 'BODY') {
      const candidates = document.querySelectorAll(
        'input:not([type="hidden"]):not([type="submit"]):not([type="button"]), textarea, [contenteditable="true"]'
      );
      for (const node of candidates) {
        const value = String(node.value || node.innerText || node.textContent || '').trim();
        const visible = node.offsetParent !== null;
        if (visible && value.length > 0) {
          el = node;
          break;
        }
      }
    }
    if (!el) el = document.body;

    let labelText = '';
    if (el.id) {
      const label = document.querySelector('label[for="' + el.id + '"]');
      if (label) labelText = label.innerText || '';
    }
    if (!labelText && el.getAttribute('aria-labelledby')) {
      const labelledBy = document.getElementById(el.getAttribute('aria-labelledby'));
      if (labelledBy) labelText = labelledBy.innerText || '';
    }

    let nearby = '';
    let container = el.parentElement;
    if (container) {
      if (container.innerText.length < 50 && container.parentElement) {
        container = container.parentElement;
      }
      nearby = String(container.innerText || '').substring(0, 1000).replace(/\\s+/g, ' ').trim();
    }

    return {
      url: window.location.href,
      title: document.title || '',
      documentReadyState: document.readyState || '',
      pendingImageCount: Array.from(document.images || []).filter((image) => !image.complete).length,
      scrollX: window.scrollX || window.pageXOffset || document.documentElement.scrollLeft || 0,
      scrollY: window.scrollY || window.pageYOffset || document.documentElement.scrollTop || 0,
      viewportWidth: window.innerWidth || document.documentElement.clientWidth || 0,
      viewportHeight: window.innerHeight || document.documentElement.clientHeight || 0,
      documentHeight: Math.max(
        document.body ? document.body.scrollHeight : 0,
        document.documentElement ? document.documentElement.scrollHeight : 0
      ),
      selection: String(window.getSelection() || ''),
      tagName: el.tagName || 'BODY',
      id: el.id || '',
      className: el.className || '',
      name: el.name || '',
      type: el.type || '',
      placeholder: el.placeholder || '',
      value: el.value || el.innerText || el.textContent || '',
      ariaLabel: el.getAttribute('aria-label') || '',
      role: el.getAttribute('role') || '',
      isContentEditable: el.isContentEditable === true,
      context: {
        label: labelText,
        nearby,
      },
    };
  } catch (e) {
    return {
      error: String(e),
      url: window.location.href,
      title: document.title || '',
    };
  }
})()
`

function toRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object') return null
  return value as Record<string, unknown>
}

function toText(value: unknown): string {
  if (typeof value === 'string') return value
  if (value == null) return ''
  return String(value)
}

function toFocusElement(state: Record<string, unknown>): BrowserBindingFocusElement | null {
  const tagName = toText(state.tagName).trim()
  const tagUpper = tagName.toUpperCase()
  const value = toText(state.value)
  const isEditable = tagUpper === 'INPUT' || tagUpper === 'TEXTAREA' || tagUpper === 'SELECT' || Boolean(state.isContentEditable)
  if (!isEditable && value.trim().length === 0) {
    return null
  }

  return {
    tagName: tagName ? tagName.toLowerCase() : undefined,
    id: toText(state.id).trim() || undefined,
    className: toText(state.className).trim() || undefined,
    placeholder: toText(state.placeholder).trim() || undefined,
    value: value || undefined,
    type: toText(state.type).trim() || undefined,
  }
}

export async function fetchBrowserRuntimeContext(
  execute: BrowserExecuteFn | undefined,
  viewportId: string
): Promise<BrowserRuntimeContext | null> {
  if (!execute || !viewportId) return null

  try {
    const raw = await execute(viewportId, BROWSER_RUNTIME_CONTEXT_SCRIPT)
    const response = toRecord(raw)
    const success = response && 'success' in response ? response.success !== false : true
    if (!success) return null

    const payload = toRecord(response?.result) || response
    if (!payload) return null

    const nextState = { ...payload }
    if (toText(nextState.error).length > 0) {
      // Keep URL/title even on script errors for page identity update.
      return {
        state: {
          url: toText(nextState.url),
          title: toText(nextState.title),
        },
        focusElement: null,
      }
    }

    return {
      state: nextState,
      focusElement: toFocusElement(nextState),
    }
  } catch {
    return null
  }
}
