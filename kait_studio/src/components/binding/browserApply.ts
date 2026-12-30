export type BrowserBindingApplyMode = 'replace' | 'append'

export function buildBrowserBindingApplyScript(
  payload: string,
  mode: BrowserBindingApplyMode
): string {
  return `
    (function () {
      const payload = ${JSON.stringify(payload)}
      const mode = ${JSON.stringify(mode)}

      const dispatchInputEvents = (el) => {
        el.dispatchEvent(new Event('input', { bubbles: true }))
        el.dispatchEvent(new Event('change', { bubbles: true }))
      }

      const setInputValue = (input, nextValue) => {
        const proto = Object.getPrototypeOf(input)
        const descriptor = Object.getOwnPropertyDescriptor(proto, 'value')
        if (descriptor && typeof descriptor.set === 'function') {
          descriptor.set.call(input, nextValue)
        } else {
          input.value = nextValue
        }
      }

      const findDeepActive = (root = document) => {
        let el = root.activeElement
        while (el && el.shadowRoot && el.shadowRoot.activeElement) {
          el = el.shadowRoot.activeElement
        }
        return el
      }

      const isEditable = (el) =>
        !!el &&
        (
          el.tagName === 'INPUT' ||
          el.tagName === 'TEXTAREA' ||
          el.isContentEditable === true
        )

      let target = findDeepActive()
      if (!isEditable(target)) {
        target = document.querySelector('input:not([type="hidden"]):not([type="submit"]):not([type="button"]), textarea, [contenteditable="true"]')
      }

      if (!isEditable(target)) {
        return { success: false, error: 'No editable target in page' }
      }

      target.focus()

      if (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA') {
        const input = target
        const current = String(input.value || '')
        let nextValue = payload

        if (mode === 'append') {
          const start = Number.isInteger(input.selectionStart) ? input.selectionStart : current.length
          const end = Number.isInteger(input.selectionEnd) ? input.selectionEnd : current.length
          nextValue = current.slice(0, start) + payload + current.slice(end)
        }

        setInputValue(input, nextValue)
        const cursor = nextValue.length
        if (typeof input.setSelectionRange === 'function') {
          input.setSelectionRange(cursor, cursor)
        }
        dispatchInputEvents(input)
        return { success: true, method: 'input', tagName: input.tagName }
      }

      if (target.isContentEditable) {
        const editable = target
        if (mode === 'replace') {
          editable.textContent = payload
        } else {
          const selection = window.getSelection()
          if (selection && selection.rangeCount > 0) {
            const range = selection.getRangeAt(0)
            range.deleteContents()
            const node = document.createTextNode(payload)
            range.insertNode(node)
            range.setStartAfter(node)
            range.collapse(true)
            selection.removeAllRanges()
            selection.addRange(range)
          } else {
            editable.appendChild(document.createTextNode(payload))
          }
        }
        dispatchInputEvents(editable)
        return { success: true, method: 'contentEditable', tagName: editable.tagName }
      }

      return { success: false, error: 'Unsupported target element' }
    })();
  `
}
