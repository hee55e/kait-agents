import clsx from 'clsx'
import { ArrowDown } from 'lucide-react'
import { memo, useEffect, useMemo, useRef, useState } from 'react'

type ScrollToLatestButtonSize = 'auto' | 'compact' | 'default'

interface ScrollToLatestButtonProps {
  visible: boolean
  onClick: () => void
  className?: string
  size?: ScrollToLatestButtonSize
}

const AUTO_COMPACT_WIDTH_THRESHOLD = 420

function ScrollToLatestButton({
  visible,
  onClick,
  className,
  size = 'auto',
}: ScrollToLatestButtonProps) {
  const buttonRef = useRef<HTMLButtonElement | null>(null)
  const [parentWidth, setParentWidth] = useState<number | null>(null)

  useEffect(() => {
    if (size !== 'auto') return

    const parent = buttonRef.current?.parentElement
    if (!parent) return

    const updateWidth = (nextWidth?: number) => {
      const measuredWidth = Math.round(nextWidth ?? parent.clientWidth ?? 0)
      setParentWidth((prev) => (prev === measuredWidth ? prev : measuredWidth))
    }

    updateWidth()

    if (typeof ResizeObserver === 'undefined') return

    const observer = new ResizeObserver((entries) => {
      const nextWidth = entries[0]?.contentRect?.width
      updateWidth(nextWidth)
    })

    observer.observe(parent)
    return () => observer.disconnect()
  }, [size])

  const resolvedSize = useMemo<Exclude<ScrollToLatestButtonSize, 'auto'>>(() => {
    if (size !== 'auto') return size
    if (parentWidth !== null && parentWidth <= AUTO_COMPACT_WIDTH_THRESHOLD) {
      return 'compact'
    }
    return 'default'
  }, [parentWidth, size])

  const sizeClassName = resolvedSize === 'compact' ? 'h-8 w-8' : 'h-9 w-9'
  const iconSize = resolvedSize === 'compact' ? 13 : 15

  return (
    <button
      ref={buttonRef}
      type="button"
      aria-label="Scroll to latest message"
      data-size={resolvedSize}
      onClick={onClick}
      className={clsx(
        'pointer-events-auto inline-flex items-center justify-center rounded-full border border-ide-border bg-ide-elevated text-ide-muted backdrop-blur-md transition-all duration-200 ease-out hover:-translate-y-0.5 hover:bg-ide-hover hover:text-ide-text focus:outline-none focus:ring-2 focus:ring-ide-accent focus:ring-offset-2 focus:ring-offset-ide-bg active:translate-y-0 active:scale-[0.98] shadow-none',
        sizeClassName,
        visible
          ? 'translate-y-0 opacity-100 scale-100'
          : 'pointer-events-none translate-y-2 opacity-0 scale-95',
        className
      )}
    >
      <ArrowDown size={iconSize} strokeWidth={2.1} />
    </button>
  )
}

export default memo(ScrollToLatestButton)
