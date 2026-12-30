import { memo, type ElementType, type ReactNode } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'

interface InspectorSectionProps {
  title: string
  icon?: ElementType
  expanded: boolean
  onToggle: () => void
  color?: string
  children: ReactNode
}

const InspectorSection = memo(function InspectorSection({
  title,
  icon: Icon,
  expanded,
  onToggle,
  color,
  children,
}: InspectorSectionProps) {
  return (
    <div className="debug-section">
      <button
        type="button"
        onClick={onToggle}
        className="debug-section-header"
      >
        <div className="debug-section-title">
          {Icon && <Icon size={12} className={color || ''} />}
          <span>{title}</span>
        </div>
        {expanded ? (
          <ChevronDown size={14} className="text-ide-muted" />
        ) : (
          <ChevronRight size={14} className="text-ide-muted" />
        )}
      </button>
      {expanded && (
        <div className="debug-section-content">
          {children}
        </div>
      )}
    </div>
  )
})

export default InspectorSection
