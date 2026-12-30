export const TEXTAREA_MEASURE_PROPERTIES = [
  'box-sizing',
  'width',
  'padding-top',
  'padding-right',
  'padding-bottom',
  'padding-left',
  'border-top-width',
  'border-right-width',
  'border-bottom-width',
  'border-left-width',
  'font-family',
  'font-size',
  'font-style',
  'font-feature-settings',
  'font-kerning',
  'font-weight',
  'font-variant-ligatures',
  'letter-spacing',
  'line-height',
  'tab-size',
  'text-align',
  'text-indent',
  'text-transform',
  'white-space',
  'word-break',
  'overflow-wrap',
] as const

export function measureTextareaCaretPosition(textarea: HTMLTextAreaElement, position: number): { left: number; top: number } {
  const style = window.getComputedStyle(textarea)
  const mirror = document.createElement('div')
  TEXTAREA_MEASURE_PROPERTIES.forEach((property) => {
    mirror.style.setProperty(property, style.getPropertyValue(property))
  })
  mirror.style.position = 'absolute'
  mirror.style.visibility = 'hidden'
  mirror.style.pointerEvents = 'none'
  mirror.style.whiteSpace = 'pre-wrap'
  mirror.style.wordBreak = 'break-word'
  mirror.style.overflowWrap = 'break-word'
  mirror.style.overflow = 'hidden'
  mirror.style.top = '0'
  mirror.style.left = '-9999px'
  mirror.style.width = `${textarea.clientWidth}px`

  const textBeforeCaret = textarea.value.slice(0, position)
  mirror.textContent = textBeforeCaret
  const marker = document.createElement('span')
  marker.textContent = textarea.value.slice(position, position + 1) || '.'
  mirror.appendChild(marker)
  document.body.appendChild(mirror)

  const left = marker.offsetLeft - textarea.scrollLeft
  const top = marker.offsetTop - textarea.scrollTop
  document.body.removeChild(mirror)
  return { left, top }
}
