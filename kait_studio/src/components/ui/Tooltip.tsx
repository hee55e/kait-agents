import {
  memo,
  useState,
  useRef,
  useEffect,
  cloneElement,
  type ReactElement,
  type ReactNode,
  type MouseEvent,
  type FocusEvent,
} from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'

// =============================================================================
// Types
// =============================================================================

export type TooltipPlacement = 'top' | 'bottom' | 'left' | 'right'
export type TooltipVariant = 'default' | 'profile-card'

interface Position {
  x: number
  y: number
}

export interface TooltipProps {
  /** 트리거 요소 (단일 React 요소) */
  children: ReactElement<{
    ref?: React.Ref<HTMLElement>
    onMouseEnter?: (e: MouseEvent) => void
    onMouseLeave?: (e: MouseEvent) => void
    onFocus?: (e: FocusEvent) => void
    onBlur?: (e: FocusEvent) => void
    title?: string
  }>
  /** 툴팁 내용 */
  content: ReactNode
  /** 툴팁 위치 */
  placement?: TooltipPlacement
  /** 표시 지연 시간 (ms) */
  delay?: number
  /** 트리거와의 간격 (px) */
  offset?: number
  /** Disable 여부 */
  disabled?: boolean
  /** Add CSS 클래스 */
  className?: string
  /** Visual treatment. Keep domain-specific contents outside this primitive. */
  variant?: TooltipVariant
}

export type TooltipTriggerProps = TooltipProps

// =============================================================================
// Tooltip Component
// =============================================================================

/**
 * Tooltip Component
 *
 * 호버시 나타나는 툴팁
 *
 * @example
 * <Tooltip content="This is a tooltip">
 *   <button>Hover me</button>
 * </Tooltip>
 *
 * <Tooltip content="Settings" placement="bottom" delay={200}>
 *   <IconButton icon={<Settings />} />
 * </Tooltip>
 */
const Tooltip = memo(function Tooltip({
  children,
  content,
  placement = 'top',
  delay = 150,
  offset = 8,
  disabled = false,
  className,
  variant = 'default',
}: TooltipProps) {
  const [visible, setVisible] = useState(false)
  const [position, setPosition] = useState<Position>({ x: 0, y: 0 })
  const triggerRef = useRef<HTMLElement>(null)
  const tooltipRef = useRef<HTMLDivElement>(null)
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  const calculatePosition = (): void => {
    if (!triggerRef.current || !tooltipRef.current) return

    const triggerRect = triggerRef.current.getBoundingClientRect()
    const tooltipRect = tooltipRef.current.getBoundingClientRect()
    const viewportWidth = window.innerWidth
    const viewportHeight = window.innerHeight

    let x = 0
    let y = 0

    // 기본 위치 계산
    switch (placement) {
      case 'top':
        x = triggerRect.left + triggerRect.width / 2 - tooltipRect.width / 2
        y = triggerRect.top - tooltipRect.height - offset
        break
      case 'bottom':
        x = triggerRect.left + triggerRect.width / 2 - tooltipRect.width / 2
        y = triggerRect.bottom + offset
        break
      case 'left':
        x = triggerRect.left - tooltipRect.width - offset
        y = triggerRect.top + triggerRect.height / 2 - tooltipRect.height / 2
        break
      case 'right':
        x = triggerRect.right + offset
        y = triggerRect.top + triggerRect.height / 2 - tooltipRect.height / 2
        break
    }

    // 뷰포트 경계 처리
    if (x < 8) x = 8
    if (x + tooltipRect.width > viewportWidth - 8) {
      x = viewportWidth - tooltipRect.width - 8
    }
    if (y < 8) y = 8
    if (y + tooltipRect.height > viewportHeight - 8) {
      y = viewportHeight - tooltipRect.height - 8
    }

    setPosition({ x, y })
  }

  const handleMouseEnter = (): void => {
    if (disabled) return
    timeoutRef.current = setTimeout(() => {
      setVisible(true)
    }, delay)
  }

  const handleMouseLeave = (): void => {
    if (timeoutRef.current) {
      clearTimeout(timeoutRef.current)
    }
    setVisible(false)
  }

  useEffect(() => {
    if (visible) {
      calculatePosition()
    }
  }, [visible]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    return () => {
      if (timeoutRef.current) {
        clearTimeout(timeoutRef.current)
      }
    }
  }, [])

  if (!content) return children

  const trigger = cloneElement(children, {
    ref: triggerRef,
    title: undefined,
    onMouseEnter: (e: MouseEvent) => {
      handleMouseEnter()
      children.props.onMouseEnter?.(e)
    },
    onMouseLeave: (e: MouseEvent) => {
      handleMouseLeave()
      children.props.onMouseLeave?.(e)
    },
    onFocus: (e: FocusEvent) => {
      handleMouseEnter()
      children.props.onFocus?.(e)
    },
    onBlur: (e: FocusEvent) => {
      handleMouseLeave()
      children.props.onBlur?.(e)
    },
  })

  return (
    <>
      {trigger}
      {visible &&
        createPortal(
          <div
            ref={tooltipRef}
            role="tooltip"
            className={clsx('tooltip', variant !== 'default' && `tooltip--${variant}`, className)}
            style={{
              position: 'fixed',
              left: position.x,
              top: position.y,
              zIndex: 'var(--z-tooltip)',
            }}
          >
            <div className="tooltip-content">{content}</div>
          </div>,
          document.body
        )}
    </>
  )
})

// =============================================================================
// TooltipTrigger Component
// =============================================================================

/**
 * TooltipTrigger - 래퍼 없이 사용할 때
 */
const TooltipTrigger = memo(function TooltipTrigger({
  children,
  ...tooltipProps
}: TooltipTriggerProps) {
  return <Tooltip {...tooltipProps}>{children}</Tooltip>
})

// =============================================================================
// Exports
// =============================================================================

export default Tooltip
export { Tooltip, TooltipTrigger }
