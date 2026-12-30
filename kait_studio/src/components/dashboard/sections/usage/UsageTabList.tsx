import { useRef, type KeyboardEvent, type ReactNode } from 'react'

export interface UsageTabItem {
  id: string
  label: string
  icon?: ReactNode
}

interface UsageTabListProps {
  tabs: readonly UsageTabItem[]
  activeTab: string
  label: string
  idPrefix: string
  onChange: (tabId: string) => void
  compact?: boolean
}

export default function UsageTabList({
  tabs,
  activeTab,
  label,
  idPrefix,
  onChange,
  compact = false,
}: UsageTabListProps) {
  const buttonRefs = useRef<Array<HTMLButtonElement | null>>([])

  const focusTab = (index: number) => {
    const normalizedIndex = (index + tabs.length) % tabs.length
    const nextTab = tabs[normalizedIndex]
    if (!nextTab) return
    onChange(nextTab.id)
    buttonRefs.current[normalizedIndex]?.focus()
  }

  const handleKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (event.key === 'ArrowRight') {
      event.preventDefault()
      focusTab(index + 1)
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault()
      focusTab(index - 1)
    } else if (event.key === 'Home') {
      event.preventDefault()
      focusTab(0)
    } else if (event.key === 'End') {
      event.preventDefault()
      focusTab(tabs.length - 1)
    }
  }

  return (
    <div
      className={compact ? 'dashboard-usage-tabs dashboard-usage-tabs--compact' : 'dashboard-usage-tabs'}
      role="tablist"
      aria-label={label}
    >
      {tabs.map((tab, index) => {
        const selected = tab.id === activeTab
        return (
          <button
            key={tab.id}
            ref={(node) => {
              buttonRefs.current[index] = node
            }}
            id={`${idPrefix}-tab-${tab.id}`}
            type="button"
            role="tab"
            aria-selected={selected}
            aria-controls={`${idPrefix}-panel-${tab.id}`}
            tabIndex={selected ? 0 : -1}
            className={selected ? 'dashboard-usage-tab dashboard-usage-tab--active' : 'dashboard-usage-tab'}
            onClick={() => onChange(tab.id)}
            onKeyDown={(event) => handleKeyDown(event, index)}
          >
            {tab.icon}
            <span>{tab.label}</span>
          </button>
        )
      })}
    </div>
  )
}
