import {
  memo,
  forwardRef,
  createContext,
  useContext,
  useState,
  type ReactNode,
  type HTMLAttributes,
  type ButtonHTMLAttributes,
} from 'react'
import clsx from 'clsx'

// =============================================================================
// Types
// =============================================================================

export type TabsListVariant = 'default' | 'underline' | 'pills'

interface TabsContextValue {
  value: string | undefined
  onValueChange: (value: string) => void
}

export interface TabsProps extends HTMLAttributes<HTMLDivElement> {
  /** 현재 Select된 탭 값 (제어 모드) */
  value?: string
  /** 기본 Select 탭 값 (비제어 모드) */
  defaultValue?: string
  /** 탭 변경 핸들러 */
  onValueChange?: (value: string) => void
  /** 자식 요소 */
  children: ReactNode
}

export interface TabsListProps extends HTMLAttributes<HTMLDivElement> {
  /** 자식 요소 */
  children: ReactNode
  /** 스타일 변형 */
  variant?: TabsListVariant
}

export interface TabsTriggerProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  /** 탭 값 (필수) */
  value: string
  /** 탭 라벨 */
  children: ReactNode
  /** 아이콘 */
  icon?: ReactNode
}

export interface TabsContentProps extends HTMLAttributes<HTMLDivElement> {
  /** 탭 값 (필수) */
  value: string
  /** 탭 컨텐츠 */
  children: ReactNode
}

export interface SimpleTabItem {
  /** 탭 고유 ID */
  id: string
  /** 탭 라벨 */
  label: string
  /** 탭 컨텐츠 */
  content: ReactNode
  /** 아이콘 */
  icon?: ReactNode
  /** Disable 여부 */
  disabled?: boolean
}

export interface SimpleTabsProps extends Omit<HTMLAttributes<HTMLDivElement>, 'onChange'> {
  /** 탭 목록 */
  tabs: SimpleTabItem[]
  /** 기본 Select 탭 ID */
  defaultTab?: string
  /** 탭 변경 핸들러 */
  onChange?: (tabId: string) => void
}

// =============================================================================
// Context
// =============================================================================

const TabsContext = createContext<TabsContextValue | null>(null)

// =============================================================================
// Constants
// =============================================================================

const listVariantClasses: Record<TabsListVariant, string> = {
  default: 'flex items-center gap-1 p-1 bg-ide-panel rounded-lg',
  underline: 'flex items-center gap-4 border-b border-ide-border',
  pills: 'flex items-center gap-2',
}

// =============================================================================
// Tabs Component
// =============================================================================

/**
 * Tabs Component
 *
 * 탭 네비게이션 컴포넌트
 *
 * @example
 * <Tabs defaultValue="tab1">
 *   <TabsList>
 *     <TabsTrigger value="tab1">Tab 1</TabsTrigger>
 *     <TabsTrigger value="tab2">Tab 2</TabsTrigger>
 *   </TabsList>
 *   <TabsContent value="tab1">Content 1</TabsContent>
 *   <TabsContent value="tab2">Content 2</TabsContent>
 * </Tabs>
 */
const Tabs = forwardRef<HTMLDivElement, TabsProps>(function Tabs(
  {
    value: controlledValue,
    defaultValue,
    onValueChange,
    children,
    className,
    ...props
  },
  ref
) {
  const [uncontrolledValue, setUncontrolledValue] = useState(defaultValue)
  const isControlled = controlledValue !== undefined
  const value = isControlled ? controlledValue : uncontrolledValue

  const handleValueChange = (newValue: string): void => {
    if (!isControlled) {
      setUncontrolledValue(newValue)
    }
    onValueChange?.(newValue)
  }

  return (
    <TabsContext.Provider value={{ value, onValueChange: handleValueChange }}>
      <div ref={ref} className={className} {...props}>
        {children}
      </div>
    </TabsContext.Provider>
  )
})

// =============================================================================
// TabsList Component
// =============================================================================

/**
 * TabsList Component
 */
const TabsList = forwardRef<HTMLDivElement, TabsListProps>(function TabsList(
  { children, variant = 'default', className, ...props },
  ref
) {
  return (
    <div
      ref={ref}
      role="tablist"
      className={clsx(listVariantClasses[variant], className)}
      {...props}
    >
      {children}
    </div>
  )
})

// =============================================================================
// TabsTrigger Component
// =============================================================================

/**
 * TabsTrigger Component
 */
const TabsTrigger = forwardRef<HTMLButtonElement, TabsTriggerProps>(function TabsTrigger(
  { value, children, disabled, icon, className, ...props },
  ref
) {
  const context = useContext(TabsContext)
  const isSelected = context?.value === value

  return (
    <button
      ref={ref}
      role="tab"
      aria-selected={isSelected}
      disabled={disabled}
      onClick={() => context?.onValueChange(value)}
      className={clsx(
        'inline-flex items-center justify-center gap-2 px-3 py-1.5 text-sm font-medium rounded-md transition-colors duration-150',
        isSelected
          ? 'bg-ide-bg text-ide-text'
          : 'text-ide-muted hover:text-ide-text hover:bg-ide-hover',
        disabled && 'opacity-50 cursor-not-allowed',
        className
      )}
      {...props}
    >
      {icon && <span className="flex-shrink-0">{icon}</span>}
      {children}
    </button>
  )
})

// =============================================================================
// TabsContent Component
// =============================================================================

/**
 * TabsContent Component
 */
const TabsContent = forwardRef<HTMLDivElement, TabsContentProps>(function TabsContent(
  { value, children, className, ...props },
  ref
) {
  const context = useContext(TabsContext)
  const isSelected = context?.value === value

  if (!isSelected) return null

  return (
    <div
      ref={ref}
      role="tabpanel"
      className={clsx('animate-fade-in', className)}
      {...props}
    >
      {children}
    </div>
  )
})

// =============================================================================
// SimpleTabs Component
// =============================================================================

/**
 * SimpleTabs - 간단한 탭 컴포넌트
 *
 * @example
 * <SimpleTabs
 *   tabs={[
 *     { id: 'tab1', label: 'Tab 1', content: <div>Content 1</div> },
 *     { id: 'tab2', label: 'Tab 2', content: <div>Content 2</div> },
 *   ]}
 * />
 */
const SimpleTabs = memo(function SimpleTabs({
  tabs,
  defaultTab,
  onChange,
  className,
}: SimpleTabsProps) {
  const [activeTab, setActiveTab] = useState(defaultTab || tabs[0]?.id)

  const handleTabChange = (tabId: string): void => {
    setActiveTab(tabId)
    onChange?.(tabId)
  }

  const activeContent = tabs.find((tab) => tab.id === activeTab)?.content

  return (
    <div className={className}>
      <TabsList>
        {tabs.map((tab) => (
          <TabsTrigger
            key={tab.id}
            value={tab.id}
            icon={tab.icon}
            disabled={tab.disabled}
            className={activeTab === tab.id ? 'bg-ide-bg text-ide-text' : ''}
            onClick={() => handleTabChange(tab.id)}
          >
            {tab.label}
          </TabsTrigger>
        ))}
      </TabsList>
      <div className="mt-3 animate-fade-in">{activeContent}</div>
    </div>
  )
})

// =============================================================================
// Exports
// =============================================================================

export { Tabs, TabsList, TabsTrigger, TabsContent, SimpleTabs }
