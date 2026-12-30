/**
 * GenerativeFieldRenderer - AI-Driven Dynamic Form Fields
 *
 * Renders the top N most relevant fields for a node based on:
 * - Node type context
 * - Field priority scoring
 * - Current field values
 *
 * Remaining fields are accessible via "Show more" expansion.
 *
 * @example
 * <GenerativeFieldRenderer
 *   nodeType="llm_node"
 *   nodeData={localData}
 *   allFields={getFieldsForNodeType('llm_node')}
 *   maxVisibleFields={3}
 *   onFieldChange={handleChange}
 * />
 */

import {
  memo,
  useState,
  useCallback,
  useMemo,
  type ReactNode,
} from 'react'
import clsx from 'clsx'
import { ChevronDown, ChevronUp, Sparkles, AlertCircle } from 'lucide-react'

import {
  type FieldDefinition,
  type PrioritizedField,
  getTopPriorityFields,
} from './utils/fieldPriority'
import { resolveFieldIntent, getFieldSemantic } from './types/intent'
import { useTranslation } from '../../locales'

// ============================================================
// Types
// ============================================================

export interface GenerativeFieldRendererProps {
  /** Node type for priority context */
  nodeType: string
  /** Current node data */
  nodeData: Record<string, unknown>
  /** All available fields for this node type */
  allFields: FieldDefinition[]
  /** Maximum visible fields (default: 3) */
  maxVisibleFields?: number
  /** Field change handler */
  onFieldChange: (key: string, value: unknown) => void
  /** Recently edited fields (for priority boost) */
  recentlyEdited?: string[]
  /** Custom field renderer */
  renderField?: (field: PrioritizedField, value: unknown, onChange: (value: unknown) => void) => ReactNode
  /** Show AI priority indicators */
  showPriorityIndicators?: boolean
  /** Additional class name */
  className?: string
}

// ============================================================
// Default Field Renderers
// ============================================================

interface DefaultFieldProps {
  field: PrioritizedField
  value: unknown
  onChange: (value: unknown) => void
  nodeType: string
}

const DefaultTextField = memo(function DefaultTextField({
  field,
  value,
  onChange,
}: DefaultFieldProps) {
  const { t } = useTranslation()
  return (
    <input
      type="text"
      value={(value as string) ?? ''}
      onChange={(e) => onChange(e.target.value)}
      placeholder={field.placeholder ?? t('properties.generative.enterPlaceholder', { label: field.label.toLowerCase() })}
      className="input w-full"
    />
  )
})

const DefaultTextareaField = memo(function DefaultTextareaField({
  field,
  value,
  onChange,
}: DefaultFieldProps) {
  const { t } = useTranslation()
  return (
    <textarea
      value={(value as string) ?? ''}
      onChange={(e) => onChange(e.target.value)}
      placeholder={field.placeholder ?? t('properties.generative.enterPlaceholder', { label: field.label.toLowerCase() })}
      className="input w-full min-h-[80px] resize-y"
      rows={3}
    />
  )
})

const DefaultSelectField = memo(function DefaultSelectField({
  field,
  value,
  onChange,
}: DefaultFieldProps) {
  const { t } = useTranslation()
  return (
    <select
      value={(value as string) ?? ''}
      onChange={(e) => onChange(e.target.value)}
      className="input w-full"
    >
      <option value="">{t('properties.generative.selectPlaceholder', { label: field.label.toLowerCase() })}</option>
      {field.options?.map((opt) => (
        <option key={opt.value} value={opt.value}>
          {opt.label}
        </option>
      ))}
    </select>
  )
})

const DefaultNumberField = memo(function DefaultNumberField({
  field,
  value,
  onChange,
}: DefaultFieldProps) {
  return (
    <input
      type="number"
      value={(value as number) ?? ''}
      onChange={(e) => onChange(parseFloat(e.target.value) || 0)}
      placeholder={field.placeholder ?? '0'}
      className="input w-full"
    />
  )
})

const DefaultBooleanField = memo(function DefaultBooleanField({
  field,
  value,
  onChange,
}: DefaultFieldProps) {
  return (
    <label className="flex items-center gap-2 cursor-pointer">
      <input
        type="checkbox"
        checked={Boolean(value)}
        onChange={(e) => onChange(e.target.checked)}
        className="w-4 h-4 rounded border-ide-border focus:ring-ide-accent"
      />
      <span className="text-sm text-ide-text">{field.label}</span>
    </label>
  )
})

const DefaultRangeField = memo(function DefaultRangeField({
  field,
  value,
  onChange,
}: DefaultFieldProps) {
  const numValue = (value as number) ?? (field.defaultValue as number) ?? 0.5
  return (
    <div className="flex items-center gap-3">
      <input
        type="range"
        min={0}
        max={1}
        step={0.1}
        value={numValue}
        onChange={(e) => onChange(parseFloat(e.target.value))}
        className="flex-1 h-2 rounded-lg appearance-none cursor-pointer accent-ide-accent"
      />
      <span className="text-sm text-ide-muted w-10 text-right">
        {numValue.toFixed(1)}
      </span>
    </div>
  )
})

function getDefaultRenderer(fieldType: string) {
  switch (fieldType) {
    case 'text':
      return DefaultTextField
    case 'textarea':
      return DefaultTextareaField
    case 'select':
      return DefaultSelectField
    case 'number':
      return DefaultNumberField
    case 'boolean':
      return DefaultBooleanField
    case 'range':
      return DefaultRangeField
    default:
      return DefaultTextField
  }
}

// ============================================================
// Field Wrapper with Priority Indicator
// ============================================================

interface FieldWrapperProps {
  field: PrioritizedField
  nodeType: string
  showPriorityIndicator: boolean
  children: ReactNode
}

const FieldWrapper = memo(function FieldWrapper({
  field,
  nodeType,
  showPriorityIndicator,
  children,
}: FieldWrapperProps) {
  const hasValue = field.key in (field as any).nodeData
  const intent = resolveFieldIntent(
    field.key,
    field.type,
    nodeType,
    field.required ?? false,
    hasValue,
    field.priority
  )
  const semantic = getFieldSemantic(field.key, nodeType)

  const isUrgent = intent.urgency === 'critical'
  const isHighPriority = field.priority > 100

  return (
    <div
      className={clsx(
        'generative-field animate-soft-leap-in-fast',
        isUrgent && 'generative-field--urgent',
        isHighPriority && 'generative-field--priority'
      )}
    >
      {/* Field Header */}
      <div className="flex items-center justify-between mb-1.5">
        <label className="text-sm font-medium text-ide-text flex items-center gap-1.5">
          {field.label}
          {field.required && (
            <span className="text-ide-error text-xs">*</span>
          )}
          {showPriorityIndicator && isHighPriority && (
            <Sparkles size={12} className="text-ide-accent opacity-60" />
          )}
          {isUrgent && (
            <AlertCircle size={12} className="text-ide-error" />
          )}
        </label>
      </div>

      {/* Field Description (on hover/focus) */}
      {field.description && (
        <p className="text-xs text-ide-muted mb-1.5">{field.description}</p>
      )}

      {/* Field Input */}
      {children}

      {/* Semantic hint (AI-interpretable) */}
      {showPriorityIndicator && semantic !== field.label && (
        <p className="text-xs mt-1 italic">
          {semantic}
        </p>
      )}
    </div>
  )
})

// ============================================================
// Main Component
// ============================================================

const GenerativeFieldRenderer = memo(function GenerativeFieldRenderer({
  nodeType,
  nodeData,
  allFields,
  maxVisibleFields = 3,
  onFieldChange,
  recentlyEdited,
  renderField,
  showPriorityIndicators = false,
  className,
}: GenerativeFieldRendererProps) {
  const { t } = useTranslation()
  const [showAll, setShowAll] = useState(false)

  // Calculate prioritized fields
  const { visible, hidden } = useMemo(() => {
    return getTopPriorityFields(allFields, nodeType, nodeData, maxVisibleFields, {
      recentlyEdited,
    })
  }, [allFields, nodeType, nodeData, maxVisibleFields, recentlyEdited])

  const fieldsToShow = showAll ? [...visible, ...hidden] : visible
  const hasHiddenFields = hidden.length > 0

  const handleFieldChange = useCallback(
    (key: string) => (value: unknown) => {
      onFieldChange(key, value)
    },
    [onFieldChange]
  )

  const toggleShowAll = useCallback(() => {
    setShowAll((prev) => !prev)
  }, [])

  return (
    <div className={clsx('generative-field-renderer', className)}>
      {/* Priority Fields */}
      <div className="space-y-4 stagger-children-fast">
        {fieldsToShow.map((field) => {
          const value = nodeData[field.key]

          // Use custom renderer if provided
          if (renderField) {
            return (
              <FieldWrapper
                key={field.key}
                field={{ ...field, nodeData } as any}
                nodeType={nodeType}
                showPriorityIndicator={showPriorityIndicators}
              >
                {renderField(field, value, handleFieldChange(field.key))}
              </FieldWrapper>
            )
          }

          // Use default renderer based on field type
          const Renderer = getDefaultRenderer(field.type)
          return (
            <FieldWrapper
              key={field.key}
              field={{ ...field, nodeData } as any}
              nodeType={nodeType}
              showPriorityIndicator={showPriorityIndicators}
            >
              <Renderer
                field={field}
                value={value}
                onChange={handleFieldChange(field.key)}
                nodeType={nodeType}
              />
            </FieldWrapper>
          )
        })}
      </div>

      {/* Show More / Less Toggle */}
      {hasHiddenFields && (
        <button
          type="button"
          onClick={toggleShowAll}
          className={clsx(
            'mt-4 w-full py-2 px-3 text-sm text-ide-muted',
            'flex items-center justify-center gap-2',
            '',
            'rounded-lg border border-ide-border/50',
            'transition-colors duration-150',
            'focus:outline-none focus:ring-2 focus:ring-ide-accent/30'
          )}
        >
          {showAll ? (
            <>
              <ChevronUp size={14} />
              {t('properties.generative.showLess')}
            </>
          ) : (
            <>
              <ChevronDown size={14} />
              {t('properties.generative.showMoreFields', { count: hidden.length })}
            </>
          )}
        </button>
      )}
    </div>
  )
})

export default GenerativeFieldRenderer
export { GenerativeFieldRenderer }
