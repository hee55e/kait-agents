import type { PointerEvent } from 'react'

const LIVE_MARKDOWN_SCROLLBAR_HIT_SLOP_PX = 1

function getPixelValue(value: string): number {
  return Number.parseFloat(value) || 0
}

function isPointerInsideRange(value: number, start: number, end: number): boolean {
  return value >= start - LIVE_MARKDOWN_SCROLLBAR_HIT_SLOP_PX && value <= end + LIVE_MARKDOWN_SCROLLBAR_HIT_SLOP_PX
}

export function isLiveMarkdownNativeScrollbarPointerDown(event: PointerEvent<HTMLTextAreaElement>): boolean {
  const target = event.currentTarget
  const rect = target.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return false

  const style = window.getComputedStyle(target)
  const borderLeft = getPixelValue(style.borderLeftWidth)
  const borderRight = getPixelValue(style.borderRightWidth)
  const borderTop = getPixelValue(style.borderTopWidth)
  const borderBottom = getPixelValue(style.borderBottomWidth)
  const verticalScrollbarWidth = Math.max(0, target.offsetWidth - target.clientWidth - borderLeft - borderRight)
  const horizontalScrollbarHeight = Math.max(0, target.offsetHeight - target.clientHeight - borderTop - borderBottom)
  const hasVerticalScrollRange = target.scrollHeight > target.clientHeight
  const hasHorizontalScrollRange = target.scrollWidth > target.clientWidth

  if (hasVerticalScrollRange && verticalScrollbarWidth > 0) {
    const scrollbarOnLeft = style.direction === 'rtl'
    const verticalStart = scrollbarOnLeft
      ? rect.left + borderLeft
      : rect.right - borderRight - verticalScrollbarWidth
    const verticalEnd = scrollbarOnLeft
      ? rect.left + borderLeft + verticalScrollbarWidth
      : rect.right - borderRight

    if (isPointerInsideRange(event.clientX, verticalStart, verticalEnd)) {
      return true
    }
  }

  if (hasHorizontalScrollRange && horizontalScrollbarHeight > 0) {
    const horizontalStart = rect.bottom - borderBottom - horizontalScrollbarHeight
    const horizontalEnd = rect.bottom - borderBottom
    return isPointerInsideRange(event.clientY, horizontalStart, horizontalEnd)
  }

  return false
}
