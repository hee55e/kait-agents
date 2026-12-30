function getExecCommand(): ((command: string) => boolean) | null {
  if (typeof document === 'undefined') return null
  const docWithExec = document as Document & {
    execCommand?: (commandId: string) => boolean
  }
  return typeof docWithExec.execCommand === 'function'
    ? docWithExec.execCommand.bind(document)
    : null
}

export async function copyTextToClipboard(text: string): Promise<void> {
  let clipboardError: unknown = null

  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return
    } catch (error) {
      clipboardError = error
    }
  }

  if (typeof document === 'undefined' || typeof document.body === 'undefined') {
    throw clipboardError instanceof Error ? clipboardError : new Error('Clipboard API unavailable')
  }

  const execCommand = getExecCommand()
  if (!execCommand) {
    throw clipboardError instanceof Error ? clipboardError : new Error('Clipboard API unavailable')
  }

  const textarea = document.createElement('textarea')
  textarea.value = text
  textarea.setAttribute('readonly', '')
  textarea.setAttribute('aria-hidden', 'true')
  textarea.style.position = 'fixed'
  textarea.style.top = '0'
  textarea.style.left = '0'
  textarea.style.width = '1px'
  textarea.style.height = '1px'
  textarea.style.padding = '0'
  textarea.style.border = '0'
  textarea.style.outline = '0'
  textarea.style.boxShadow = 'none'
  textarea.style.background = 'transparent'
  textarea.style.opacity = '0'
  textarea.style.pointerEvents = 'none'

  const activeElement = document.activeElement instanceof HTMLElement ? document.activeElement : null
  const selection = typeof document.getSelection === 'function' ? document.getSelection() : null
  const originalRange = selection && selection.rangeCount > 0 ? selection.getRangeAt(0) : null

  document.body.appendChild(textarea)

  try {
    textarea.focus()
    textarea.select()
    textarea.setSelectionRange(0, textarea.value.length)

    const copied = execCommand('copy')
    if (!copied) {
      throw clipboardError instanceof Error ? clipboardError : new Error('Clipboard copy failed')
    }
  } finally {
    if (selection) {
      selection.removeAllRanges()
      if (originalRange) {
        selection.addRange(originalRange)
      }
    }

    if (activeElement) {
      activeElement.focus()
    }

    document.body.removeChild(textarea)
  }
}
