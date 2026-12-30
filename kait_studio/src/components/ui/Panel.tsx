import { forwardRef, memo, type ReactNode, type HTMLAttributes } from 'react'
import clsx from 'clsx'

// =============================================================================
// Types
// =============================================================================

export type PanelVariant = 'default' | 'sidebar' | 'sidebar-left' | 'sidebar-right' | 'surface' | 'surface-right' | 'surface-left'

export interface PanelProps extends HTMLAttributes<HTMLDivElement> {
  /** 패널 내용 */
  children?: ReactNode
  /** 패널 스타일 변형 */
  variant?: PanelVariant
  /** 테두리 표시 여부 */
  bordered?: boolean
}

export interface PanelHeaderProps extends HTMLAttributes<HTMLDivElement> {
  /** 헤더 내용 */
  children?: ReactNode
  /** Add 클래스 (패딩 조절 등) */
  className?: string
}

export interface PanelContentProps extends HTMLAttributes<HTMLDivElement> {
  /** 컨텐츠 */
  children?: ReactNode
  /** 스크롤 가능 여부 */
  scrollable?: boolean
  /** 패딩 제거 여부 */
  noPadding?: boolean
}

export interface PanelFooterProps extends HTMLAttributes<HTMLDivElement> {
  /** 푸터 내용 */
  children?: ReactNode
}

// =============================================================================
// Constants
// =============================================================================

const variantClasses: Record<PanelVariant, string> = {
  default: 'bg-ide-panel flex flex-col h-full overflow-hidden',
  sidebar: 'panel-sidebar',
  'sidebar-left': 'panel-sidebar-left',
  'sidebar-right': 'panel-sidebar-right',
  surface: 'panel-surface flex flex-col h-full overflow-hidden',
  'surface-right': 'flex flex-col h-full overflow-hidden',
  'surface-left': 'flex flex-col h-full overflow-hidden',
}

// =============================================================================
// Panel Component
// =============================================================================

/**
 * Panel Component
 *
 * 레이아웃의 기본 구성 요소 (사이드바, 메인 패널 등)
 *
 * @example
 * <Panel variant="sidebar">
 *   <PanelHeader>Title</PanelHeader>
 *   <PanelContent>Content</PanelContent>
 *   <PanelFooter>Footer</PanelFooter>
 * </Panel>
 */
const Panel = forwardRef<HTMLDivElement, PanelProps>(function Panel(
  {
    children,
    variant = 'default',
    bordered = false,
    className,
    ...props
  },
  ref
) {
  return (
    <div
      ref={ref}
      className={clsx(
        variantClasses[variant],
        bordered && 'border border-ide-border',
        className
      )}
      {...props}
    >
      {children}
    </div>
  )
})

// =============================================================================
// PanelHeader Component
// =============================================================================

/**
 * PanelHeader Component
 *
 * 패널 상단 영역 (제목, 툴바 등)
 * layout_shell.css의 .panel-chrome 스타일 사용
 */
const PanelHeader = forwardRef<HTMLDivElement, PanelHeaderProps>(function PanelHeader(
  { children, className, ...props },
  ref
) {
  return (
    <div
      ref={ref}
      className={clsx('panel-chrome px-4 py-3 shrink-0', className)}
      {...props}
    >
      {children}
    </div>
  )
})

// =============================================================================
// PanelContent Component
// =============================================================================

/**
 * PanelContent Component
 *
 * 패널 메인 컨텐츠 영역
 */
const PanelContent = forwardRef<HTMLDivElement, PanelContentProps>(function PanelContent(
  {
    children,
    scrollable = true,
    noPadding = false,
    className,
    ...props
  },
  ref
) {
  return (
    <div
      ref={ref}
      className={clsx(
        'flex-1 min-h-0 min-w-0', // Flex items collapse fix
        scrollable && 'overflow-y-auto scrollbar-thin',
        !scrollable && 'overflow-hidden',
        !noPadding && 'p-4',
        className
      )}
      {...props}
    >
      {children}
    </div>
  )
})

// =============================================================================
// PanelFooter Component
// =============================================================================

/**
 * PanelFooter Component
 *
 * 패널 하단 영역
 */
const PanelFooter = forwardRef<HTMLDivElement, PanelFooterProps>(function PanelFooter(
  { children, className, ...props },
  ref
) {
  return (
    <div
      ref={ref}
      className={clsx('panel-footer shrink-0', className)}
      {...props}
    >
      {children}
    </div>
  )
})

// =============================================================================
// Exports
// =============================================================================

export default memo(Panel)
export { Panel, PanelHeader, PanelContent, PanelFooter }
