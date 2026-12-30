import { useState, type ChangeEvent } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import PropertyField from '../PropertyField'
import ToolSelector from './ToolSelector'

/** Select option type */
interface SelectOption {
  value: string
  label: string
}

/** Nested option for nested_config */
interface NestedOption {
  key: string
  label: string
  description?: string
  default?: boolean
}

/** Schema option for node fields */
interface SchemaOption {
  key: string
  type: 'tool_selector' | 'boolean' | 'number' | 'select' | 'nested_config'
  label: string
  helper?: string
  description?: string
  default?: unknown
  min?: number
  max?: number
  step?: number
  options?: Array<SelectOption | string>
  nested_options?: NestedOption[]
}

/** Tool type for tool selector */
interface Tool {
  name: string
  display_name?: string
  description?: string
}

/** LLM config type */
interface LLMConfig {
  enable_tool_recursion?: boolean
  [key: string]: unknown
}

/** Component props */
interface NodeSchemaFieldProps {
  option: SchemaOption
  value: unknown
  onChange: (value: unknown) => void
  llmConfig?: LLMConfig
  availableTools?: Tool[]
}

/** Nested field props */
interface NodeSchemaNestedFieldProps {
  option: SchemaOption
  value: Record<string, unknown> | undefined
  onChange: (value: Record<string, unknown>) => void
}

/**
 * NodeSchemaField - 노드 스키마 기반 동적 필드 렌더링
 */
function NodeSchemaField({ option, value, onChange, llmConfig, availableTools }: NodeSchemaFieldProps) {
  const { key, type, label, helper, description } = option

  // 조건부 렌더링: max_iterations는 enable_tool_recursion이 true일 때만
  if (key === 'max_iterations' && !(llmConfig?.enable_tool_recursion ?? true)) {
    return null
  }

  switch (type) {
    case 'tool_selector':
      return (
        <PropertyField label={label} helper={helper}>
          <ToolSelector
            value={(value as string[]) || []}
            onChange={onChange}
            availableTools={availableTools || []}
          />
        </PropertyField>
      )

    case 'boolean':
      return (
        <label className="flex items-center gap-2 cursor-pointer py-1">
          <input
            type="checkbox"
            checked={(value as boolean) ?? (option.default as boolean) ?? false}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(e.target.checked)}
            className="rounded border-ide-border accent-ide-accent"
          />
          <span className="text-xs text-ide-text">{label}</span>
          {description && (
            <span className="text-3xs text-ide-muted">({description})</span>
          )}
        </label>
      )

    case 'number':
      return (
        <PropertyField label={label} helper={helper}>
          <input
            type="number"
            min={option.min}
            max={option.max}
            step={option.step ?? 1}
            value={(value as number) ?? (option.default as number) ?? 0}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(parseInt(e.target.value) || (option.default as number) || 0)}
            className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text focus:outline-none focus:border-ide-accent"
          />
        </PropertyField>
      )

    case 'select':
      return (
        <PropertyField label={label} helper={helper}>
          <select
            value={(value as string) ?? (option.default as string) ?? ''}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange(e.target.value)}
            className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text focus:outline-none focus:border-ide-accent"
          >
            {(option.options || []).map((opt) => {
              const optValue = typeof opt === 'object' ? opt.value : opt
              const optLabel = typeof opt === 'object' ? opt.label : opt
              return (
                <option key={optValue} value={optValue}>
                  {optLabel}
                </option>
              )
            })}
          </select>
        </PropertyField>
      )

    case 'nested_config':
      return (
        <NodeSchemaNestedField
          option={option}
          value={value as Record<string, unknown> | undefined}
          onChange={onChange as (value: Record<string, unknown>) => void}
        />
      )

    default:
      return null
  }
}

/**
 * NodeSchemaNestedField - 노드 스키마용 중첩 필드
 */
function NodeSchemaNestedField({ option, value, onChange }: NodeSchemaNestedFieldProps) {
  const [expanded, setExpanded] = useState(false)
  const currentValue = value || {}

  const handleNestedChange = (key: string, val: unknown) => {
    onChange({ ...currentValue, [key]: val })
  }

  return (
    <div className="border border-ide-border rounded overflow-hidden">
      <button
        onClick={() => setExpanded(!expanded)}
        className="w-full flex items-center gap-2 px-2 py-1.5 bg-ide-panel text-left"
      >
        {expanded ? <ChevronDown size={10} /> : <ChevronRight size={10} />}
        <span className="text-xs font-medium text-ide-text">{option.label}</span>
      </button>
      {expanded && (
        <div className="p-2 space-y-2 bg-ide-sidebar">
          {option.description && (
            <div className="text-3xs text-ide-muted pb-1 border-b border-ide-border">
              {option.description}
            </div>
          )}
          {(option.nested_options || []).map((nestedOpt) => (
            <label key={nestedOpt.key} className="flex items-center gap-2 cursor-pointer py-0.5">
              <input
                type="checkbox"
                checked={(currentValue[nestedOpt.key] as boolean) ?? nestedOpt.default ?? true}
                onChange={(e: ChangeEvent<HTMLInputElement>) => handleNestedChange(nestedOpt.key, e.target.checked)}
                className="rounded border-ide-border accent-ide-accent"
              />
              <div className="flex-1">
                <span className="text-xs text-ide-text">{nestedOpt.label}</span>
                {nestedOpt.description && (
                  <div className="text-3xs text-ide-muted">{nestedOpt.description}</div>
                )}
              </div>
            </label>
          ))}
        </div>
      )}
    </div>
  )
}

export default NodeSchemaField
