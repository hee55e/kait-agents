import { useState, useCallback, useEffect, useRef, type ChangeEvent, type DragEvent } from 'react'
import { ChevronDown, ChevronRight, HelpCircle, Plus, X, FolderOpen, FileText, Settings, Upload, Link as LinkIcon, Brain, Sparkles, Loader2, RefreshCw } from 'lucide-react'
import clsx from 'clsx'
import FolderTreeBrowser from './widgets/FolderTreeBrowser'
import NeuralManagementModal from './widgets/NeuralManagementModal'
import WorkspaceManagementModal from './widgets/WorkspaceManagementModal'
import ProjectManagementModal from './widgets/ProjectManagementModal'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'
import apiClient from '../../api/client'
import { loadProcessorsCached } from '../../resources/processorDiscoveryResource'

/**
 * Field Schema Types
 */
interface FieldSchema {
  type?: 'boolean' | 'integer' | 'number' | 'string' | 'array' | 'object'
  ui_type?: string
  label?: string
  description?: string
  helper?: string
  default?: unknown
  enum?: string[]
  required?: boolean
  format?: string
  placeholder?: string
  pattern?: string
  minimum?: number
  maximum?: number
  step?: number
  items?: FieldSchema
  properties?: Record<string, FieldSchema>
  ui_options?: {
    labels?: Record<string, string>
    tokens?: Record<string, number>
    allow_none?: boolean
    [key: string]: unknown
  }
}

interface ConfigSchema {
  properties?: Record<string, FieldSchema>
  [key: string]: unknown
}

interface Manifest {
  config_schema?: ConfigSchema
  [key: string]: unknown
}

/**
 * File/Folder Config Types
 */
interface FileObject {
  filename: string
  file_path?: string
  content?: string
  mime_type?: string
  size?: number
}

interface FolderConfig {
  name?: string
  folder_path: string
  recursive?: boolean
  file_extensions?: string[]
  exclude_patterns?: string[]
  max_files?: number
  max_file_size?: string
  max_file_content_length?: number
}

type FileValue = string | FileObject

interface FullConfig {
  root_path?: string
  focus?: FileValue[]
  files?: FileObject[]
  folders?: FolderConfig[]
  [key: string]: unknown
}

/**
 * Component Props
 */
interface FilterConfigRendererProps {
  manifest: Manifest | null
  config: Record<string, unknown>
  onChange: (config: Record<string, unknown>) => void
  processorId?: string
}

interface ConfigFieldProps {
  fieldKey: string
  schema: FieldSchema
  value: unknown
  defaultValue?: unknown
  onChange: (value: unknown) => void
  fullConfig?: FullConfig
  onFullConfigChange?: (config: FullConfig) => void
  processorId?: string
}

interface FieldLabelProps {
  label: string
  description?: string
  helper?: string
}

interface BooleanFieldProps {
  fieldKey: string
  schema: FieldSchema
  value: boolean
  onChange: (value: boolean) => void
}

interface NumberFieldProps {
  fieldKey: string
  schema: FieldSchema
  value: number | undefined
  onChange: (value: number | undefined) => void
}

interface StringFieldProps {
  fieldKey: string
  schema: FieldSchema
  value: string
  onChange: (value: string) => void
}

interface ArrayFieldProps {
  fieldKey: string
  schema: FieldSchema
  value: unknown[]
  onChange: (value: unknown[]) => void
}

interface ObjectFieldProps {
  fieldKey: string
  schema: FieldSchema
  value: Record<string, unknown>
  onChange: (value: Record<string, unknown>) => void
}

interface ButtonGroupWidgetProps {
  fieldKey: string
  schema: FieldSchema
  value: string
  onChange: (value: string) => void
}

interface CustomWidgetFieldProps {
  fieldKey: string
  schema: FieldSchema
  value: unknown
  onChange: (value: unknown) => void
  fullConfig?: FullConfig
  onFullConfigChange?: (config: FullConfig) => void
  processorId?: string
}

interface BrowserModalProps {
  isOpen: boolean
  onClose: () => void
  title: string
  mode: 'file' | 'folder' | 'both'
  multiple: boolean
  value: string[]
  onSelect: (selected: string[], browsedPath?: string) => void
  rootPath?: string
  returnRelative?: boolean
}

const EMPTY_PATH_SELECTION: string[] = []

interface FilePickerWidgetProps {
  fieldKey: string
  schema: FieldSchema
  value: FileValue[]
  onChange: (value: FileValue[]) => void
  rootPath?: string
  fullConfig?: FullConfig
  onFullConfigChange?: (config: FullConfig) => void
}

interface FolderPickerWidgetProps {
  fieldKey: string
  schema: FieldSchema
  value: string
  onChange: (value: string) => void
}

interface FolderConfigWidgetProps {
  fieldKey: string
  schema: FieldSchema
  value: FolderConfig[]
  onChange: (value: FolderConfig[]) => void
}

interface FolderConfigItemProps {
  folder: FolderConfig
  isExpanded: boolean
  onToggleExpand: () => void
  onChange: (field: keyof FolderConfig, value: unknown) => void
  onRemove: () => void
}

interface ProjectFileAttachmentWidgetProps {
  fieldKey: string
  schema: FieldSchema
  value: FileObject[]
  onChange: (value: FileObject[]) => void
}

interface NeuralManagementLauncherWidgetProps {
  fieldKey: string
  schema: FieldSchema
  processorId?: string
}

interface WorkspaceManagementLauncherWidgetProps {
  fieldKey: string
  schema: FieldSchema
  fullConfig?: FullConfig
  onFullConfigChange?: (config: FullConfig) => void
}

interface ProjectManagementLauncherWidgetProps {
  fieldKey: string
  schema: FieldSchema
  fullConfig?: FullConfig
  onFullConfigChange?: (config: FullConfig) => void
}

interface UserCorpusPickerWidgetProps {
  fieldKey: string
  schema: FieldSchema
  value: string[]
  onChange: (value: string[]) => void
}

interface CorpusProcessorOption {
  id: string
  name: string
  updatedAt?: string
  description?: string
}

/**
 * FilterConfigRenderer - Manifest 기반 동적 UI Create기
 *
 * manifest.config_schema를 읽어서 자동으로 Settings UI를 렌더링합니다.
 *
 * 지원 타입:
 * - boolean: 토글 스위치
 * - integer/number: 숫자 Input/슬라이더
 * - string: 텍스트 Input
 * - array: 배열 에디터
 * - object: 중첩 Settings
 *
 * 커스텀 위젯 (ui_type):
 * - file_picker_multi: 파일 다중 Select기
 * - folder_picker: Select folder기
 * - folder_config_multi: 폴더 Settings (복잡)
 */
function FilterConfigRenderer({ manifest, config, onChange, processorId }: FilterConfigRendererProps) {
  const schema = manifest?.config_schema || {}
  const properties = schema.properties || {}

  const handleFieldChange = useCallback((field: string, value: unknown) => {
    onChange({
      ...config,
      [field]: value,
    })
  }, [config, onChange])

  if (Object.keys(properties).length === 0) {
    return (
      <div className="text-xs text-ide-muted italic">
        No configurable options.
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {Object.entries(properties).map(([fieldKey, fieldSchema]) => (
        <ConfigField
          key={fieldKey}
          fieldKey={fieldKey}
          schema={fieldSchema}
          value={config[fieldKey]}
          defaultValue={fieldSchema.default}
          onChange={(value) => handleFieldChange(fieldKey, value)}
          fullConfig={config as FullConfig}
          onFullConfigChange={onChange as (config: FullConfig) => void}
          processorId={processorId}
        />
      ))}
    </div>
  )
}

/**
 * ConfigField - 개별 필드 렌더러
 */
function ConfigField({ fieldKey, schema, value, defaultValue, onChange, fullConfig, onFullConfigChange, processorId }: ConfigFieldProps) {
  const currentValue = value !== undefined ? value : defaultValue

  // ui_type이 있으면 커스텀 위젯 사용
  if (schema.ui_type) {
    return (
      <CustomWidgetField
        fieldKey={fieldKey}
        schema={schema}
        fullConfig={fullConfig}
        onFullConfigChange={onFullConfigChange}
        value={currentValue}
        onChange={onChange}
        processorId={processorId}
      />
    )
  }

  // 기본 타입 처리
  switch (schema.type) {
    case 'boolean':
      return (
        <BooleanField
          fieldKey={fieldKey}
          schema={schema}
          value={currentValue as boolean}
          onChange={onChange as (value: boolean) => void}
        />
      )

    case 'integer':
    case 'number':
      return (
        <NumberField
          fieldKey={fieldKey}
          schema={schema}
          value={currentValue as number | undefined}
          onChange={onChange as (value: number | undefined) => void}
        />
      )

    case 'string':
      return (
        <StringField
          fieldKey={fieldKey}
          schema={schema}
          value={currentValue as string}
          onChange={onChange as (value: string) => void}
        />
      )

    case 'array':
      return (
        <ArrayField
          fieldKey={fieldKey}
          schema={schema}
          value={currentValue as unknown[]}
          onChange={onChange as (value: unknown[]) => void}
        />
      )

    case 'object':
      return (
        <ObjectField
          fieldKey={fieldKey}
          schema={schema}
          value={currentValue as Record<string, unknown>}
          onChange={onChange as (value: Record<string, unknown>) => void}
        />
      )

    default:
      return (
        <div className="text-xs text-ide-muted">
          Unsupported type: {schema.type}
        </div>
      )
  }
}

/**
 * FieldLabel - 필드 레이블 컴포넌트
 */
function FieldLabel({ label, description, helper }: FieldLabelProps) {
  return (
    <div className="flex items-center gap-1.5 mb-1.5">
      <span className="text-xs font-medium text-ide-text">{label}</span>
      {(description || helper) && (
        <div className="group relative">
          <HelpCircle size={12} className="text-ide-muted cursor-help" />
          <div className="absolute bottom-full left-0 mb-1 px-2 py-1 bg-ide-panel border border-ide-border rounded text-2xs text-ide-muted whitespace-nowrap opacity-0 invisible group-hover:opacity-100 group-hover:visible transition-all z-10 max-w-xs">
            {description || helper}
          </div>
        </div>
      )}
    </div>
  )
}

/**
 * BooleanField - 토글 스위치
 */
function BooleanField({ fieldKey, schema, value, onChange }: BooleanFieldProps) {
  return (
    <div>
      <div className="flex items-center justify-between">
        <FieldLabel
          label={schema.label || fieldKey}
          description={schema.description}
          helper={schema.helper}
        />
        <button
          type="button"
          role="switch"
          aria-label={schema.label || fieldKey}
          aria-checked={Boolean(value)}
          onClick={() => onChange(!value)}
          className={clsx(
            'relative w-9 h-5 rounded-full transition-colors',
            value ? 'bg-ide-accent' : 'bg-ide-border'
          )}
        >
          <span
            className={clsx(
              'absolute top-0.5 w-4 h-4 rounded-full bg-white transition-transform',
              value ? 'left-[18px]' : 'left-0.5'
            )}
          />
        </button>
      </div>
    </div>
  )
}

/**
 * NumberField - 숫자 Input/슬라이더
 */
function NumberField({ fieldKey, schema, value, onChange }: NumberFieldProps) {
  const hasRange = schema.minimum !== undefined && schema.maximum !== undefined

  return (
    <div>
      <FieldLabel
        label={schema.label || fieldKey}
        description={schema.description}
        helper={schema.helper}
      />
      <div className="flex items-center gap-3">
        <input
          type="number"
          value={value ?? ''}
          onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(e.target.value ? Number(e.target.value) : undefined)}
          min={schema.minimum}
          max={schema.maximum}
          step={schema.step || 1}
          placeholder={schema.placeholder}
          className="flex-1 px-2.5 py-1.5 text-xs bg-ide-panel border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent text-ide-text"
        />
        {hasRange && (
          <input
            type="range"
            value={(value ?? schema.default ?? schema.minimum) as string | number | readonly string[]}
            onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(Number(e.target.value))}
            min={schema.minimum}
            max={schema.maximum}
            step={schema.step || 1}
            className="flex-1 accent-ide-accent"
          />
        )}
      </div>
      {schema.helper && (
        <p className="mt-1 text-2xs text-ide-muted">{schema.helper}</p>
      )}
    </div>
  )
}

/**
 * StringField - 텍스트 Input
 */
function StringField({ fieldKey, schema, value, onChange }: StringFieldProps) {
  // enum이 있으면 select
  if (schema.enum) {
    return (
      <div>
        <FieldLabel
          label={schema.label || fieldKey}
          description={schema.description}
          helper={schema.helper}
        />
        <select
          value={value ?? ''}
          onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange(e.target.value)}
          className="w-full px-2.5 py-1.5 text-xs bg-ide-panel border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent text-ide-text"
        >
          {schema.ui_options?.allow_none !== false && !schema.required && <option value="">None</option>}
          {schema.enum.map(option => (
            <option key={option} value={option}>{option}</option>
          ))}
        </select>
      </div>
    )
  }

  return (
    <div>
      <FieldLabel
        label={schema.label || fieldKey}
        description={schema.description}
        helper={schema.helper}
      />
      <input
        type={schema.format === 'password' ? 'password' : 'text'}
        value={value ?? ''}
        onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(e.target.value)}
        placeholder={schema.placeholder}
        pattern={schema.pattern}
        className="w-full px-2.5 py-1.5 text-xs bg-ide-panel border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent text-ide-text"
      />
    </div>
  )
}

/**
 * ArrayField - 배열 에디터
 */
function ArrayField({ fieldKey, schema, value, onChange }: ArrayFieldProps) {
  const items = value || []
  const itemSchema = schema.items || { type: 'string' }

  const handleAdd = () => {
    const defaultItem = itemSchema.default || (itemSchema.type === 'string' ? '' : null)
    onChange([...items, defaultItem])
  }

  const handleRemove = (index: number) => {
    onChange(items.filter((_, i) => i !== index))
  }

  const handleItemChange = (index: number, newValue: unknown) => {
    const newItems = [...items]
    newItems[index] = newValue
    onChange(newItems)
  }

  return (
    <div>
      <div className="flex items-center justify-between mb-2">
        <FieldLabel
          label={schema.label || fieldKey}
          description={schema.description}
          helper={schema.helper}
        />
        <button
          type="button"
          onClick={handleAdd}
          className="p-1 text-ide-accent rounded"
          title="Add item"
        >
          <Plus size={14} />
        </button>
      </div>
      <div className="space-y-2">
        {items.map((item, index) => (
          <div key={index} className="flex items-center gap-2">
            {itemSchema.type === 'string' ? (
              <input
                type="text"
                value={(item as string) || ''}
                onChange={(e: ChangeEvent<HTMLInputElement>) => handleItemChange(index, e.target.value)}
                className="flex-1 px-2.5 py-1.5 text-xs bg-ide-panel border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent text-ide-text"
              />
            ) : (
              <span className="flex-1 text-xs text-ide-muted">
                {JSON.stringify(item)}
              </span>
            )}
            <button
              type="button"
              onClick={() => handleRemove(index)}
              className="p-1 text-ide-muted hover:text-red-400 hover:bg-red-400/10 rounded"
            >
              <X size={14} />
            </button>
          </div>
        ))}
        {items.length === 0 && (
          <div className="text-2xs text-ide-muted italic py-2">
            No items. Click + to add.
          </div>
        )}
      </div>
    </div>
  )
}

/**
 * ObjectField - 중첩 객체 Settings
 */
function ObjectField({ fieldKey, schema, value, onChange }: ObjectFieldProps) {
  const [expanded, setExpanded] = useState(true)
  const properties = schema.properties || {}
  const currentValue = value || {}

  const handleFieldChange = (field: string, newFieldValue: unknown) => {
    onChange({
      ...currentValue,
      [field]: newFieldValue,
    })
  }

  return (
    <div className="border border-ide-border/50 rounded-lg overflow-hidden">
      <button
        type="button"
        onClick={() => setExpanded(!expanded)}
        className="w-full flex items-center gap-2 px-3 py-2 hover:bg-ide-panel text-left"
      >
        {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        <span className="text-xs font-medium text-ide-text">
          {schema.label || fieldKey}
        </span>
      </button>
      {expanded && (
        <div className="p-3 space-y-3">
          {Object.entries(properties).map(([subKey, subSchema]) => (
            <ConfigField
              key={subKey}
              fieldKey={subKey}
              schema={subSchema}
              value={currentValue[subKey]}
              defaultValue={subSchema.default}
              onChange={(newValue) => handleFieldChange(subKey, newValue)}
            />
          ))}
        </div>
      )}
    </div>
  )
}

/**
 * ButtonGroupWidget - 버튼 그룹 위젯 (프리셋 Select)
 *
 * enum 값들을 세그먼트 버튼으로 렌더링합니다.
 * ui_options.labels에서 각 옵션의 표시 텍스트를 가져옵니다.
 */
function ButtonGroupWidget({ fieldKey, schema, value, onChange }: ButtonGroupWidgetProps) {
  const options = schema.enum || []
  const labels = schema.ui_options?.labels || {}
  const tokens = schema.ui_options?.tokens || {}
  const currentValue = value ?? schema.default

  return (
    <div>
      <FieldLabel
        label={schema.label || fieldKey}
        description={schema.description}
        helper={schema.helper}
      />
      <div className="flex bg-ide-panel border border-ide-border rounded-lg p-1 gap-1">
        {options.map((option) => {
          const isSelected = currentValue === option
          const label = labels[option] || option
          const tokenCount = tokens[option]

          return (
            <button
              key={option}
              type="button"
              onClick={() => onChange(option)}
              className={clsx(
                'flex-1 px-3 py-1.5 text-xs rounded-md transition-all',
                isSelected
                  ? 'bg-ide-accent text-white'
                  : 'text-ide-muted hover:text-ide-text'
              )}
              title={tokenCount !== undefined ? `${tokenCount.toLocaleString()} tokens` : undefined}
            >
              {label}
            </button>
          )
        })}
      </div>
      {/* 토큰 Info 표시 */}
      {tokens[currentValue as string] !== undefined && (
        <p className="mt-1.5 text-2xs text-ide-muted">
          Up to {tokens[currentValue as string].toLocaleString()} tokens can be injected into context</p>
      )}
    </div>
  )
}

/**
 * CustomWidgetField - 커스텀 위젯 라우터
 */
function CustomWidgetField({ fieldKey, schema, value, onChange, fullConfig, onFullConfigChange, processorId }: CustomWidgetFieldProps) {
  switch (schema.ui_type) {
    case 'button_group':
      return (
        <ButtonGroupWidget
          fieldKey={fieldKey}
          schema={schema}
          value={value as string}
          onChange={onChange as (value: string) => void}
        />
      )

    case 'file_picker_multi':
      return (
        <FilePickerWidget
          fieldKey={fieldKey}
          schema={schema}
          value={(value as FileValue[]) || []}
          onChange={onChange as (value: FileValue[]) => void}
          rootPath={fullConfig?.root_path}
          fullConfig={fullConfig}
          onFullConfigChange={onFullConfigChange}
        />
      )

    case 'folder_picker':
      return (
        <FolderPickerWidget
          fieldKey={fieldKey}
          schema={schema}
          value={(value as string) || ''}
          onChange={onChange as (value: string) => void}
        />
      )

    case 'folder_config_multi':
      return (
        <FolderConfigWidget
          fieldKey={fieldKey}
          schema={schema}
          value={(value as FolderConfig[]) || []}
          onChange={onChange as (value: FolderConfig[]) => void}
        />
      )

    case 'project_file_attachment':
      return (
        <ProjectFileAttachmentWidget
          fieldKey={fieldKey}
          schema={schema}
          value={(value as FileObject[]) || []}
          onChange={onChange as (value: FileObject[]) => void}
        />
      )

    case 'user_corpus_picker':
      return (
        <UserCorpusPickerWidget
          fieldKey={fieldKey}
          schema={schema}
          value={(value as string[]) || []}
          onChange={onChange as (value: string[]) => void}
        />
      )

    case 'neural_management_launcher':
      return (
        <NeuralManagementLauncherWidget
          fieldKey={fieldKey}
          schema={schema}
          processorId={processorId}
        />
      )

    case 'workspace_management_launcher':
      return (
        <WorkspaceManagementLauncherWidget
          fieldKey={fieldKey}
          schema={schema}
          fullConfig={fullConfig}
          onFullConfigChange={onFullConfigChange}
        />
      )

    case 'project_management_launcher':
      return (
        <ProjectManagementLauncherWidget
          fieldKey={fieldKey}
          schema={schema}
          fullConfig={fullConfig}
          onFullConfigChange={onFullConfigChange}
        />
      )

    default:
      return (
        <div className="text-xs text-ide-muted">
          Unsupported widget: {schema.ui_type}
        </div>
      )
  }
}

/**
 * BrowserModal - 파일/폴더 브라우저 모달
 *
 * @param rootPath - 시작 Path (workspace_filter의 root_path)
 * @param returnRelative - true면 rootPath 기준 상대 Path로 반환
 * @param onSelect - (selectedPaths, browsedPath) => void - Select Done 시 호출
 */
function BrowserModal({ isOpen, onClose, title, mode, multiple, value, onSelect, rootPath, returnRelative }: BrowserModalProps) {
  // rootPath가 있으면 상대 Path를 절대 Path로 변환 (초기값)
  const getInitialAbsolutePaths = useCallback((): string[] => {
    if (!value || value.length === 0) return []
    if (!rootPath || !returnRelative) return value
    // 상대 Path → 절대 Path
    return value.map(p => `${rootPath}\\${p.replace(/\//g, '\\')}`)
  }, [value, rootPath, returnRelative])

  // 모달 열릴 때 초기값으로 Settings
  const [localSelection, setLocalSelection] = useState<string[]>(() => getInitialAbsolutePaths())

  // 현재 탐색 중인 Path (kait_test_ui 패턴: 이 Path가 root_path로 자동 Settings됨)
  const [browsedPath, setBrowsedPath] = useState(rootPath || '')

  const wasOpenRef = useRef(false)

  // 모달이 실제로 열리는 순간에만 초기 selection을 동기화한다.
  // 열려 있는 동안의 부모 재렌더나 inline [] prop 변화로 로컬 선택이 초기화되면 안 된다.
  useEffect(() => {
    const didOpen = isOpen && !wasOpenRef.current
    if (didOpen) {
      setLocalSelection(getInitialAbsolutePaths())
      setBrowsedPath(rootPath || '')
    }
    wasOpenRef.current = isOpen
  }, [isOpen, getInitialAbsolutePaths, rootPath])

  const overlayDismiss = useOverlayDismissGuard(onClose)
  if (!isOpen) return null

  const handleLocalChange = (value: string | string[] | null) => {
    const selected = Array.isArray(value) ? value : typeof value === 'string' && value ? [value] : []
    setLocalSelection(selected)
  }

  const handleConfirm = () => {
    let result = localSelection

    // rootPath가 있고 returnRelative가 true면 상대 Path로 변환
    if (rootPath && returnRelative && localSelection.length > 0) {
      const normalizedRoot = rootPath.replace(/\\/g, '/').toLowerCase()
      result = localSelection.map(absPath => {
        const normalizedPath = absPath.replace(/\\/g, '/').toLowerCase()
        if (normalizedPath.startsWith(normalizedRoot)) {
          // 상대 Path로 변환
          let relative = absPath.substring(rootPath.length)
          // 앞쪽 슬래시/백슬래시 제거
          if (relative.startsWith('\\') || relative.startsWith('/')) {
            relative = relative.substring(1)
          }
          return relative.replace(/\\/g, '/')
        }
        return absPath
      })
    }

    // kait_test_ui 패턴: Select한 Path와 현재 탐색 중인 Path를 함께 전달
    onSelect(result, browsedPath)
    onClose()
  }

  return (
    <div
      className="fixed inset-0 z-portal flex modal-overlay-responsive modal-overlay-sheet"
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
    >
      {/* 배경 */}
      <div
        className="absolute inset-0 bg-black/60"
        onPointerDown={overlayDismiss.onOverlayPointerDown}
        onClick={overlayDismiss.onOverlayClick}
      />

      {/* 모달 */}
      <div className="modal-surface-solid modal-shell-responsive modal-shell-sheet relative flex w-full max-w-[600px] h-[min(72dvh,500px)] sm:h-[500px] flex-col overflow-hidden">
        {/* 헤더 */}
        <div className="surface-divider-bottom flex items-start justify-between gap-3 px-4 py-3">
          <div className="min-w-0 flex-1">
            <h3 className="text-sm font-medium text-ide-text break-words">{title}</h3>
            {rootPath && (
              <div
                className="mt-0.5 truncate text-2xs text-ide-muted"
                title={`Base path: ${rootPath}`}
              >
                Base path: {rootPath}
              </div>
            )}
            {!rootPath && browsedPath && (
              <div
                className="mt-0.5 break-all text-2xs text-green-400"
                title={`Browse path to root_path: ${browsedPath}`}
              >
                Browse path to root_path: {browsedPath}
              </div>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="shrink-0 p-1 rounded"
          >
            <X size={16} className="text-ide-muted" />
          </button>
        </div>

        {/* 브라우저 */}
        <div className="flex-1 p-3 sm:p-4 overflow-hidden">
          <FolderTreeBrowser
            mode={mode}
            multiple={multiple}
            value={multiple ? localSelection : (localSelection[0] ?? '')}
            onChange={handleLocalChange}
            rootPath={rootPath}
            onCurrentPathChange={setBrowsedPath}
            apiMode="workspace"
          />
        </div>

        {/* 푸터 */}
        <div className="label-surface surface-divider-top flex modal-footer-stack items-center justify-end gap-2 px-4 py-3">
          <button
            type="button"
            onClick={onClose}
            className="w-full sm:w-auto px-3 py-1.5 text-xs text-ide-muted hover:text-ide-text rounded"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={handleConfirm}
            className="w-full sm:w-auto px-3 py-1.5 text-xs bg-ide-accent text-white rounded"
          >
            Done ({localSelection.length})
          </button>
        </div>
      </div>
    </div>
  )
}

/**
 * FilePickerWidget - Select file기 (FolderTreeBrowser 연동)
 *
 * @param rootPath - 기준 Path (workspace_filter의 root_path). Settings되면 상대 Path로 Save
 * @param fullConfig - 전체 필터 Settings (원자적 업데이트용)
 * @param onFullConfigChange - 전체 Settings 변경 콜백 (root_path + focus 동시 업데이트)
 */
function FilePickerWidget({ fieldKey, schema, value, onChange, rootPath, fullConfig, onFullConfigChange }: FilePickerWidgetProps) {
  const [browserOpen, setBrowserOpen] = useState(false)
  const files = value || []

  // 문자열 배열인지 객체 배열인지 Confirm
  const isStringArray = files.length === 0 || typeof files[0] === 'string'

  // rootPath가 Settings되면 상대 Path 모드
  const useRelativePaths = !!rootPath

  /**
   * kait_test_ui 패턴: 현재 탐색 중인 폴더를 root_path로 사용
   * (selected: Select된 파일들, browsedPath: 현재 탐색 중인 폴더 Path)
   */
  const handleBrowserSelect = (selected: string[], browsedPath?: string) => {
    // kait_test_ui처럼 기존 목록에 "Add" (대체가 아님)
    const existingPaths = new Set(getCurrentPaths())
    const newPaths = selected.filter(p => !existingPaths.has(p))

    if (newPaths.length === 0) return

    // kait_test_ui 패턴: rootPath가 없고 browsedPath가 있으면 자동 Settings
    // ★ 핵심: onFullConfigChange로 root_path + focus를 원자적으로 동시 업데이트
    if (!rootPath && onFullConfigChange && browsedPath) {
      // 상대 Path로 변환
      const normalizedRoot = browsedPath.replace(/\\/g, '/').toLowerCase()
      const relativePaths = newPaths.map(absPath => {
        const normalizedPath = absPath.replace(/\\/g, '/')
        if (normalizedPath.toLowerCase().startsWith(normalizedRoot)) {
          let relative = normalizedPath.substring(browsedPath.length)
          if (relative.startsWith('/') || relative.startsWith('\\')) {
            relative = relative.substring(1)
          }
          return relative.replace(/\\/g, '/')
        }
        return absPath
      })

      // ★ 원자적 업데이트: root_path와 focus를 한 번에 Settings
      let newFocus: FileValue[]
      if (isStringArray) {
        newFocus = [...files, ...relativePaths]
      } else {
        const newFileObjects: FileObject[] = relativePaths.map(path => ({
          filename: path.split(/[/\\]/).pop() || '',
          file_path: path,
        }))
        newFocus = [...files, ...newFileObjects]
      }

      // 단일 setState로 두 필드 동시 업데이트 (서로 Overwrite 방지)
      onFullConfigChange({
        ...fullConfig,
        root_path: browsedPath,
        focus: newFocus,
      })
      return
    }

    // 기존 로직 (rootPath가 이미 있는 경우)
    if (isStringArray) {
      onChange([...files, ...newPaths])
    } else {
      // 객체 배열 형태로 변환 (project_filter 형식)
      const newFileObjects: FileObject[] = newPaths.map(path => ({
        filename: path.split(/[/\\]/).pop() || '',
        file_path: path,
      }))
      onChange([...files, ...newFileObjects])
    }
  }

  const handleRemove = (index: number) => {
    onChange(files.filter((_, i) => i !== index))
  }

  const getDisplayPath = (file: FileValue): string => {
    if (typeof file === 'string') return file
    return file.file_path || file.filename || JSON.stringify(file)
  }

  const getCurrentPaths = (): string[] => {
    return files.map(f => typeof f === 'string' ? f : f.file_path || '')
  }

  // rootPath가 없어도 onFullConfigChange가 있으면 Enable (자동 Settings 모드)
  const canAutoSetRoot = !rootPath && !!onFullConfigChange
  const isDisabled = false  // 항상 Enable

  return (
    <div>
      <div className="flex items-center justify-between mb-2">
        <FieldLabel
          label={schema.label || fieldKey}
          description={schema.description}
          helper={schema.helper}
        />
        <button
          type="button"
          onClick={() => setBrowserOpen(true)}
          disabled={isDisabled}
          className={clsx(
            "flex items-center gap-1 px-2 py-1 text-xs rounded",
            isDisabled
              ? "text-ide-muted cursor-not-allowed"
              : "text-ide-accent"
          )}
        >
          <Plus size={12} />
          <span>Add file</span>
        </button>
      </div>

      {/* rootPath 자동 Settings 안내 (kait_test_ui 패턴) */}
      {canAutoSetRoot && (
        <div className="mb-2 p-2 bg-blue-500/10 border border-blue-500/30 rounded text-2xs text-blue-200">
          The currently browsed folder will be auto-set as workspace path.</div>
      )}

      {/* Select된 파일 목록 */}
      <div className="space-y-1.5 max-h-48 overflow-y-auto">
        {files.map((file, index) => (
          <div
            key={index}
            className="group overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-xs flex items-center gap-2 px-2 py-1.5 rounded text-xs"
          >
            <FileText size={12} className="text-ide-accent shrink-0" />
            <span className="flex-1 truncate text-ide-text">{getDisplayPath(file)}</span>
            <button
              type="button"
              onClick={() => handleRemove(index)}
              className="overlay-rail overlay-rail--end overlay-reveal p-0.5 text-ide-muted hover:text-red-400"
            >
              <X size={12} />
            </button>
          </div>
        ))}
        {files.length === 0 && (
          <div className="text-2xs text-ide-muted italic py-3 text-center rounded">
            {useRelativePaths ? 'No focused files' : 'No selected files'}
          </div>
        )}
      </div>

      {/* 파일 브라우저 모달 - 새로 Add할 파일만 Select (kait_test_ui 방식) */}
      <BrowserModal
        isOpen={browserOpen}
        onClose={() => setBrowserOpen(false)}
        title={canAutoSetRoot ? 'Add focused files (auto-set path)' : (useRelativePaths ? 'Add focused files' : 'Add files')}
        mode="both"
        multiple={true}
        value={EMPTY_PATH_SELECTION}
        onSelect={handleBrowserSelect}
        rootPath={rootPath}
        returnRelative={useRelativePaths}
      />
    </div>
  )
}

/**
 * FolderPickerWidget - Select folder기 (FolderTreeBrowser 연동)
 */
function FolderPickerWidget({ fieldKey, schema, value, onChange }: FolderPickerWidgetProps) {
  const [browserOpen, setBrowserOpen] = useState(false)

  const handleBrowserSelect = (selected: string[]) => {
    // 단일 Select이므로 배열에서 첫 번째 항목 또는 Select 값
    const path = Array.isArray(selected) ? selected[0] : selected
    onChange(path || '')
  }

  return (
    <div>
      <FieldLabel
        label={schema.label || fieldKey}
        description={schema.description}
        helper={schema.helper}
      />
      <div className="flex items-center gap-2">
        <div
          onClick={() => setBrowserOpen(true)}
          className="flex-1 px-2.5 py-1.5 bg-ide-panel border border-ide-border rounded-lg text-xs text-ide-text truncate cursor-pointer hover:border-ide-accent"
        >
          {value || <span className="text-ide-muted">Click to select folder...</span>}
        </div>
        <button
          type="button"
          onClick={() => setBrowserOpen(true)}
          className="p-2 text-ide-accent rounded"
          title="Select folder"
        >
          <FolderOpen size={16} />
        </button>
        {value && (
          <button
            type="button"
            onClick={() => onChange('')}
            className="p-2 text-ide-muted hover:text-red-400 hover:bg-red-400/10 rounded"
            title="Clear selection"
          >
            <X size={16} />
          </button>
        )}
      </div>

      {/* 폴더 브라우저 모달 */}
      <BrowserModal
        isOpen={browserOpen}
        onClose={() => setBrowserOpen(false)}
        title="Select folder"
        mode="folder"
        multiple={false}
        value={value ? [value] : []}
        onSelect={handleBrowserSelect}
      />
    </div>
  )
}

/**
 * FolderConfigWidget - 폴더 Settings (복잡한 위젯)
 *
 * 여러 폴더와 각 폴더별 Settings (recursive, extensions, exclude 등)
 */
function FolderConfigWidget({ fieldKey, schema, value, onChange }: FolderConfigWidgetProps) {
  const [browserOpen, setBrowserOpen] = useState(false)
  const [editingIndex, setEditingIndex] = useState<number | null>(null)
  const folders = value || []

  const handleBrowserSelect = (selected: string[]) => {
    const newPaths = Array.isArray(selected) ? selected : [selected]
    const newFolders: FolderConfig[] = newPaths.map(path => ({
      name: path.split(/[/\\]/).pop() || 'Folder',
      folder_path: path,
      recursive: true,
      file_extensions: [],
      exclude_patterns: ['__pycache__', '.git', 'node_modules'],
      max_files: 50,
      max_file_size: '1MB',
      max_file_content_length: 0,
    }))
    onChange([...folders, ...newFolders])
  }

  const handleRemove = (index: number) => {
    onChange(folders.filter((_, i) => i !== index))
  }

  const handleFolderChange = (index: number, field: keyof FolderConfig, newValue: unknown) => {
    const newFolders = [...folders]
    newFolders[index] = {
      ...newFolders[index],
      [field]: newValue,
    }
    onChange(newFolders)
  }

  return (
    <div>
      <div className="flex items-center justify-between mb-2">
        <FieldLabel
          label={schema.label || fieldKey}
          description={schema.description}
          helper={schema.helper}
        />
        <button
          type="button"
          onClick={() => setBrowserOpen(true)}
          className="flex items-center gap-1 px-2 py-1 text-xs text-ide-accent rounded"
        >
          <Plus size={12} />
          <span>Add folder</span>
        </button>
      </div>

      {/* 폴더 목록 */}
      <div className="space-y-2">
        {folders.map((folder, index) => (
          <FolderConfigItem
            key={index}
            folder={folder}
            isExpanded={editingIndex === index}
            onToggleExpand={() => setEditingIndex(editingIndex === index ? null : index)}
            onChange={(field, value) => handleFolderChange(index, field, value)}
            onRemove={() => handleRemove(index)}
          />
        ))}
        {folders.length === 0 && (
          <div className="text-2xs text-ide-muted italic py-3 text-center rounded">
            No selected folders</div>
        )}
      </div>

      {/* 폴더 브라우저 모달 */}
      <BrowserModal
        isOpen={browserOpen}
        onClose={() => setBrowserOpen(false)}
        title="Select folder"
        mode="folder"
        multiple={true}
        value={EMPTY_PATH_SELECTION}
        onSelect={handleBrowserSelect}
      />
    </div>
  )
}

/**
 * FolderConfigItem - 개별 폴더 Settings 카드
 */
function FolderConfigItem({ folder, isExpanded, onToggleExpand, onChange, onRemove }: FolderConfigItemProps) {
  return (
    <div className="border border-ide-border/50 rounded-lg overflow-hidden">
      {/* 헤더 */}
      <div className="flex items-center gap-2 px-3 py-2">
        <button
          onClick={onToggleExpand}
          className="p-0.5 rounded"
        >
          {isExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </button>
        <FolderOpen size={14} className="text-ide-accent shrink-0" />
        <div className="flex-1 min-w-0">
          <div className="text-xs text-ide-text truncate">{folder.name || 'Folder'}</div>
          <div className="text-2xs text-ide-muted truncate">{folder.folder_path}</div>
        </div>
        <button
          onClick={onRemove}
          className="p-1 text-ide-muted hover:text-red-400 hover:bg-red-400/10 rounded"
        >
          <X size={14} />
        </button>
      </div>

      {/* 상세 Settings */}
      {isExpanded && (
        <div className="p-3 space-y-3 border-t">
          {/* Folder name */}
          <div>
            <label className="text-2xs text-ide-muted mb-1 block">Folder name</label>
            <input
              type="text"
              value={folder.name || ''}
              onChange={(e: ChangeEvent<HTMLInputElement>) => onChange('name', e.target.value)}
              className="w-full px-2 py-1 text-xs bg-ide-panel border border-ide-border rounded focus:outline-none focus:border-ide-accent"
            />
          </div>

          {/* Include subfolders */}
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={folder.recursive !== false}
              onChange={(e: ChangeEvent<HTMLInputElement>) => onChange('recursive', e.target.checked)}
              className="w-3.5 h-3.5 rounded border-ide-border accent-ide-accent"
            />
            <span className="text-xs text-ide-text">Include subfolders</span>
          </label>

          {/* 파일 확장자 */}
          <div>
            <label className="text-2xs text-ide-muted mb-1 block">File extensions (comma-separated)</label>
            <input
              type="text"
              value={(folder.file_extensions || []).join(', ')}
              onChange={(e: ChangeEvent<HTMLInputElement>) => {
                const exts = e.target.value.split(',').map(s => s.trim()).filter(Boolean)
                onChange('file_extensions', exts)
              }}
              placeholder=".py, .js, .md"
              className="w-full px-2 py-1 text-xs bg-ide-panel border border-ide-border rounded focus:outline-none focus:border-ide-accent"
            />
          </div>

          {/* 제외 패턴 */}
          <div>
            <label className="text-2xs text-ide-muted mb-1 block">Exclude patterns (comma-separated)</label>
            <input
              type="text"
              value={(folder.exclude_patterns || []).join(', ')}
              onChange={(e: ChangeEvent<HTMLInputElement>) => {
                const patterns = e.target.value.split(',').map(s => s.trim()).filter(Boolean)
                onChange('exclude_patterns', patterns)
              }}
              placeholder="node_modules, __pycache__, .git"
              className="w-full px-2 py-1 text-xs bg-ide-panel border border-ide-border rounded focus:outline-none focus:border-ide-accent"
            />
          </div>

          {/* Max file count */}
          <div className="flex items-center gap-3">
            <label className="text-2xs text-ide-muted">Max file count</label>
            <input
              type="number"
              value={folder.max_files || 50}
              onChange={(e: ChangeEvent<HTMLInputElement>) => onChange('max_files', Number(e.target.value))}
              min={1}
              max={500}
              className="w-20 px-2 py-1 text-xs bg-ide-panel border border-ide-border rounded focus:outline-none focus:border-ide-accent"
            />
          </div>

          {/* Max file size */}
          <div className="flex items-center gap-3">
            <label className="text-2xs text-ide-muted">Max file size</label>
            <input
              type="text"
              value={folder.max_file_size || '1MB'}
              onChange={(e: ChangeEvent<HTMLInputElement>) => onChange('max_file_size', e.target.value)}
              placeholder="1MB"
              className="w-20 px-2 py-1 text-xs bg-ide-panel border border-ide-border rounded focus:outline-none focus:border-ide-accent"
            />
          </div>
        </div>
      )}
    </div>
  )
}

/**
 * ProjectFileAttachmentWidget - 프로젝트 Attach file (base64 콘텐츠 Save)
 *
 * kait_test_ui의 ProjectSidebar 패턴 참조:
 * - 드래그앤드롭 파일 Upload
 * - Select file기
 * - base64 콘텐츠 읽기 및 Save
 * - 파일 크기 표시
 *
 * Save 형식:
 * [{ filename, file_path, content (base64), mime_type, size }]
 */
function ProjectFileAttachmentWidget({ fieldKey, schema, value, onChange }: ProjectFileAttachmentWidgetProps) {
  const [isDragging, setIsDragging] = useState(false)
  const [browserOpen, setBrowserOpen] = useState(false)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const files = value || []

  // 파일 크기 포맷팅
  const formatSize = (bytes: number | undefined): string => {
    if (!bytes) return ''
    if (bytes < 1024) return `${bytes} B`
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  }

  // 파일을 base64로 읽기
  const readFileAsBase64 = (file: File): Promise<FileObject> => {
    return new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => {
        // data:mime;base64,... 형식에서 base64 부분만 추출
        const result = reader.result as string
        const base64 = result.split(',')[1]
        resolve({
          filename: file.name,
          content: base64,
          mime_type: file.type || 'application/octet-stream',
          size: file.size,
          // file_path는 로컬에서 드래그앤드롭 할 경우 없음
        })
      }
      reader.onerror = reject
      reader.readAsDataURL(file)
    })
  }

  // Add file 핸들러 (드래그앤드롭 또는 파일Select)
  const handleAddFiles = async (fileList: File[]) => {
    const existingNames = new Set(files.map(f => f.filename))
    const newFiles: FileObject[] = []

    for (const file of fileList) {
      // 중복 파일 건너뛰기
      if (existingNames.has(file.name)) continue

      try {
        const fileData = await readFileAsBase64(file)
        newFiles.push(fileData)
        existingNames.add(file.name)
      } catch (err) {
        console.error('Failed to read file:', file.name, err)
      }
    }

    if (newFiles.length > 0) {
      onChange([...files, ...newFiles])
    }
  }

  // 드래그앤드롭 핸들러
  const handleDragOver = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(true)
  }

  const handleDragLeave = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(false)
  }

  const handleDrop = async (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(false)

    const droppedFiles = Array.from(e.dataTransfer.files)
    if (droppedFiles.length > 0) {
      await handleAddFiles(droppedFiles)
    }
  }

  // Select file 핸들러
  const handleFileInputChange = async (e: ChangeEvent<HTMLInputElement>) => {
    const selectedFiles = Array.from(e.target.files || [])
    if (selectedFiles.length > 0) {
      await handleAddFiles(selectedFiles)
    }
    // 같은 파일 다시 Select 가능하도록 Reset
    e.target.value = ''
  }

  // 파일 제거
  const handleRemove = (index: number) => {
    onChange(files.filter((_, i) => i !== index))
  }

  // 파일 시스템에서 Path로 Add (FolderTreeBrowser 연동)
  const handleBrowserSelect = (selectedPaths: string[]) => {
    // Path로 Select한 경우: 파일 내용 없이 Path만 Save (백엔드가 읽음)
    const existingPaths = new Set(files.map(f => f.file_path).filter(Boolean))
    const newPathFiles: FileObject[] = selectedPaths
      .filter(p => !existingPaths.has(p))
      .map(path => ({
        filename: path.split(/[/\\]/).pop() || '',
        file_path: path,
        // content는 없음 - 백엔드가 file_path로 읽음
      }))

    if (newPathFiles.length > 0) {
      onChange([...files, ...newPathFiles])
    }
  }

  return (
    <div>
      <div className="flex items-center justify-between mb-2">
        <FieldLabel
          label={schema.label || fieldKey}
          description={schema.description}
          helper={schema.helper}
        />
        <div className="flex items-center gap-1">
          {/* Select file 버튼 */}
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            className="flex items-center gap-1 px-2 py-1 text-xs text-ide-accent rounded"
            title="Select file"
          >
            <Upload size={12} />
            <span>Upload</span>
          </button>
          {/* Path 지정 버튼 */}
          <button
            type="button"
            onClick={() => setBrowserOpen(true)}
            className="flex items-center gap-1 px-2 py-1 text-xs text-ide-accent rounded"
            title="Set file path"
          >
            <LinkIcon size={12} />
            <span>Path</span>
          </button>
        </div>
      </div>

      {/* 숨겨진 파일 input */}
      <input
        ref={fileInputRef}
        type="file"
        multiple
        onChange={handleFileInputChange}
        className="hidden"
      />

      {/* 드래그앤드롭 영역 */}
      <div
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        className={clsx(
          'border-2 border-dashed rounded-lg p-4 mb-3 transition-colors text-center',
          isDragging
            ? 'border-ide-accent'
            : 'border-ide-border/50 hover:border-ide-border'
        )}
      >
        <Upload size={20} className="mx-auto mb-2 text-ide-muted" />
        <p className="text-xs text-ide-muted">
          Drag files here or
        </p>
        <button
          type="button"
          onClick={() => fileInputRef.current?.click()}
          className="text-xs text-ide-accent hover:underline mt-1"
        >
          Select file
        </button>
      </div>

      {/* 첨부된 파일 목록 */}
      <div className="space-y-1.5 max-h-48 overflow-y-auto">
        {files.map((file, index) => (
          <div
            key={index}
            className="group overlay-anchor overlay-anchor--interactive overlay-anchor--pad-end-xs flex items-center gap-2 px-2 py-1.5 rounded text-xs"
          >
            <FileText size={12} className="text-ide-accent shrink-0" />
            <div className="flex-1 min-w-0">
              <div className="text-ide-text truncate">{file.filename}</div>
              <div className="text-2xs text-ide-muted truncate">
                {file.file_path ? (
                  <span className="flex items-center gap-1">
                    <LinkIcon size={10} />
                    {file.file_path}
                  </span>
                ) : (
                  file.size && formatSize(file.size)
                )}
              </div>
            </div>
            {/* 콘텐츠 포함 여부 표시 */}
            {file.content && (
              <span className="px-1.5 py-0.5 bg-green-500/20 text-green-400 text-2xs rounded">
                Included
              </span>
            )}
            <button
              type="button"
              onClick={() => handleRemove(index)}
              className="overlay-rail overlay-rail--end overlay-reveal p-0.5 text-ide-muted hover:text-red-400"
            >
              <X size={12} />
            </button>
          </div>
        ))}
        {files.length === 0 && (
          <div className="text-2xs text-ide-muted italic py-3 text-center rounded">
            No attached files
          </div>
        )}
      </div>

      {/* File path 브라우저 모달 */}
      <BrowserModal
        isOpen={browserOpen}
        onClose={() => setBrowserOpen(false)}
        title="Set file path"
        mode="file"
        multiple={true}
        value={EMPTY_PATH_SELECTION}
        onSelect={handleBrowserSelect}
      />
    </div>
  )
}

function normalizeIdArray(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  const deduped = new Set<string>()
  for (const item of value) {
    if (typeof item !== 'string') continue
    const normalized = item.trim()
    if (!normalized) continue
    deduped.add(normalized)
  }
  return Array.from(deduped)
}

function formatUpdatedAtLabel(raw?: string): string {
  if (!raw) return ''
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleDateString()
}

function UserCorpusPickerWidget({ fieldKey, schema, value, onChange }: UserCorpusPickerWidgetProps) {
  const [corpusOptions, setCorpusOptions] = useState<CorpusProcessorOption[]>([])
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [query, setQuery] = useState('')

  const selectedIds = normalizeIdArray(value)

  const loadCorpusOptions = useCallback(async () => {
    setLoading(true)
    setLoadError(null)
    try {
      const processors = await loadProcessorsCached()
      const mapped: CorpusProcessorOption[] = processors
        .flatMap((item) => {
          const processorType = String(item.processor_type || '').trim().toLowerCase()
          if (processorType !== 'corpus') return []
          const id =
            (typeof item.processor_id === 'string' ? item.processor_id : '') ||
            (typeof item.id === 'string' ? item.id : '')
          if (!id) return []
          const name = typeof item.name === 'string' && item.name.trim() ? item.name.trim() : id
          const updatedAt = typeof item.updated_at === 'string' ? item.updated_at : undefined
          const description = typeof item.description === 'string' ? item.description : undefined
          return [{ id, name, updatedAt, description }]
        })
        .sort((a, b) => {
          const timeA = a.updatedAt ? new Date(a.updatedAt).getTime() : 0
          const timeB = b.updatedAt ? new Date(b.updatedAt).getTime() : 0
          if (timeA !== timeB) return timeB - timeA
          return a.name.localeCompare(b.name)
        })
      setCorpusOptions(mapped)
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      setLoadError(message || 'Failed to load corpus list')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadCorpusOptions()
  }, [loadCorpusOptions])

  const loweredQuery = query.trim().toLowerCase()
  const visibleOptions = loweredQuery
    ? corpusOptions.filter((item) => (
      item.name.toLowerCase().includes(loweredQuery)
      || item.id.toLowerCase().includes(loweredQuery)
      || (item.description || '').toLowerCase().includes(loweredQuery)
    ))
    : corpusOptions

  const selectedSet = new Set(selectedIds)
  const missingSelectedIds = selectedIds.filter((id) => !corpusOptions.some((item) => item.id === id))

  const handleToggleId = (id: string) => {
    if (selectedSet.has(id)) {
      onChange(selectedIds.filter((item) => item !== id))
      return
    }
    onChange([...selectedIds, id])
  }

  const handleSelectVisible = () => {
    if (visibleOptions.length === 0) return
    const next = [...selectedIds]
    const nextSet = new Set(next)
    for (const option of visibleOptions) {
      if (nextSet.has(option.id)) continue
      next.push(option.id)
      nextSet.add(option.id)
    }
    onChange(next)
  }

  return (
    <div>
      <div className="flex items-center justify-between mb-2">
        <FieldLabel
          label={schema.label || fieldKey}
          description={schema.description}
          helper={schema.helper}
        />
        <button
          type="button"
          onClick={() => void loadCorpusOptions()}
          disabled={loading}
          className={clsx(
            'inline-flex items-center gap-1 rounded px-2 py-1 text-xs',
            loading
              ? 'cursor-not-allowed text-ide-muted'
              : 'text-ide-accent'
          )}
        >
          {loading ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />}
          Refresh
        </button>
      </div>

      <div className="rounded-lg border border-ide-border/60 p-3 space-y-2.5">
        <div className="flex items-center gap-2">
          <input
            type="text"
            value={query}
            onChange={(e: ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
            placeholder="Search user corpus..."
            className="flex-1 px-2.5 py-1.5 text-xs bg-ide-panel border border-ide-border rounded-lg focus:outline-none focus:border-ide-accent text-ide-text"
          />
          <button
            type="button"
            onClick={handleSelectVisible}
            disabled={visibleOptions.length === 0}
            className={clsx(
              'px-2.5 py-1.5 text-xs rounded-lg border',
              visibleOptions.length === 0
                ? 'cursor-not-allowed border-ide-border text-ide-muted'
                : 'border-ide-accent/40 text-ide-accent'
            )}
          >
            Select visible
          </button>
          <button
            type="button"
            onClick={() => onChange([])}
            disabled={selectedIds.length === 0}
            className={clsx(
              'px-2.5 py-1.5 text-xs rounded-lg border',
              selectedIds.length === 0
                ? 'cursor-not-allowed border-ide-border text-ide-muted'
                : 'border-red-500/40 text-red-300 hover:bg-red-500/10'
            )}
          >
            Clear
          </button>
        </div>

        <div className="flex items-center justify-between text-2xs text-ide-muted">
          <span>Selected: {selectedIds.length}</span>
          <span>Total Corpus: {corpusOptions.length}</span>
        </div>

        {loadError ? (
          <div className="rounded border border-red-500/30 bg-red-500/10 px-2 py-1.5 text-2xs text-red-300">
            {loadError}
          </div>
        ) : null}

        <div className="max-h-52 overflow-y-auto rounded border border-ide-border/50 divide-y">
          {visibleOptions.length === 0 ? (
            <div className="px-3 py-5 text-center text-2xs text-ide-muted">
              {loading ? 'Loading corpus...' : 'No corpus found.'}
            </div>
          ) : visibleOptions.map((option) => {
            const checked = selectedSet.has(option.id)
            return (
              <label
                key={option.id}
                className={clsx(
                  'flex items-start gap-2 px-3 py-2.5 cursor-pointer transition-colors',
                  checked ? '' : ''
                )}
              >
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={() => handleToggleId(option.id)}
                  className="mt-0.5 accent-ide-accent"
                />
                <div className="min-w-0 flex-1">
                  <div className="text-xs text-ide-text truncate">{option.name}</div>
                  <div className="text-2xs text-ide-muted truncate font-mono">{option.id}</div>
                  <div className="mt-0.5 text-2xs text-ide-muted flex items-center gap-2">
                    {option.updatedAt ? <span>Updated {formatUpdatedAtLabel(option.updatedAt)}</span> : null}
                    {option.description ? <span className="truncate">{option.description}</span> : null}
                  </div>
                </div>
              </label>
            )
          })}
        </div>

        {missingSelectedIds.length > 0 ? (
          <div className="rounded border border-yellow-500/30 bg-yellow-500/10 px-2 py-1.5 text-2xs text-yellow-200">
            {missingSelectedIds.length} selected IDs are not visible in current corpus list.
          </div>
        ) : null}
      </div>
    </div>
  )
}

/**
 * NeuralManagementLauncherWidget - Neural management 모달 런처
 *
 * corpus_filter에서 사용되며, 프로세서의 장기 기억(NeuralImprint)을 관리하는
 * 모달을 열 수 있는 버튼을 제공합니다.
 */
function NeuralManagementLauncherWidget({ fieldKey, schema, processorId }: NeuralManagementLauncherWidgetProps) {
  const [isModalOpen, setIsModalOpen] = useState(false)

  if (!processorId) {
    return (
      <div className="p-3 bg-yellow-500/10 border border-yellow-500/30 rounded-lg">
        <p className="text-xs text-yellow-200">
          Save the processor first to use neural management.
        </p>
      </div>
    )
  }

  return (
    <div>
      {/* 런처 버튼 */}
      <button
        type="button"
        onClick={() => setIsModalOpen(true)}
        className={clsx(
          'w-full flex items-center justify-between gap-3 px-4 py-3',
          'bg-gradient-to-r from-purple-500/10 to-blue-500/10',
          'border border-purple-500/30 rounded-lg',
          'hover:from-purple-500/20 hover:to-blue-500/20 hover:border-purple-500/50',
          'transition-all group'
        )}
      >
        <div className="flex items-center gap-3">
          <div className="p-2 bg-purple-500/20 rounded-lg">
            <Brain size={18} className="text-purple-400" />
          </div>
          <div className="text-left">
            <div className="text-sm font-medium text-ide-text">
              {schema.label || 'Neural management'}
            </div>
            <div className="text-2xs text-ide-muted mt-0.5">
              {schema.description || 'Manage processor long-term memory and knowledge modules'}
            </div>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Sparkles size={14} className="text-purple-400 opacity-70" />
          <ChevronRight size={16} className="text-ide-muted group-hover:text-ide-text transition-colors" />
        </div>
      </button>

      {/* Help */}
      {schema.helper && (
        <p className="mt-2 text-2xs text-ide-muted px-1">{schema.helper}</p>
      )}

      {/* Neural management 모달 */}
      <NeuralManagementModal
        isOpen={isModalOpen}
        onClose={() => setIsModalOpen(false)}
        processorId={processorId}
      />
    </div>
  )
}

/**
 * WorkspaceManagementLauncherWidget - Workspace management 모달 런처
 *
 * workspace_filter에서 사용되며, 포커스 파일과 디렉토리를 관리하는
 * 모달을 열 수 있는 버튼을 제공합니다.
 */
function WorkspaceManagementLauncherWidget({ fieldKey, schema, fullConfig, onFullConfigChange }: WorkspaceManagementLauncherWidgetProps) {
  const [isModalOpen, setIsModalOpen] = useState(false)

  const focusCount = fullConfig?.focus?.length || 0
  const rootPath = fullConfig?.root_path

  return (
    <div>
      {/* 런처 버튼 */}
      <button
        type="button"
        onClick={() => setIsModalOpen(true)}
        className={clsx(
          'w-full flex items-center justify-between gap-3 px-4 py-3',
          'bg-gradient-to-r from-blue-500/10 to-cyan-500/10',
          'border border-blue-500/30 rounded-lg',
          'hover:from-blue-500/20 hover:to-cyan-500/20 hover:border-blue-500/50',
          'transition-all group'
        )}
      >
        <div className="flex items-center gap-3">
          <div className="p-2 bg-blue-500/20 rounded-lg">
            <FolderOpen size={18} className="text-blue-400" />
          </div>
          <div className="text-left">
            <div className="text-sm font-medium text-ide-text">
              {schema.label || 'Workspace management'}
            </div>
            <div className="text-2xs text-ide-muted mt-0.5">
              {focusCount > 0 ? (
                <span>
                  {focusCount} files selected{rootPath && <span className="ml-1 text-blue-400">({rootPath.split(/[\\/]/).pop()})</span>}
                </span>
              ) : (
                schema.description || 'Manage focused files and directories'
              )}
            </div>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {focusCount > 0 && (
            <span className="px-2 py-0.5 bg-blue-500/20 text-blue-300 text-2xs rounded-full">
              {focusCount}
            </span>
          )}
          <ChevronRight size={16} className="text-ide-muted group-hover:text-ide-text transition-colors" />
        </div>
      </button>

      {/* Help */}
      {schema.helper && (
        <p className="mt-2 text-2xs text-ide-muted px-1">{schema.helper}</p>
      )}

      {/* Workspace management 모달 */}
      <WorkspaceManagementModal
        isOpen={isModalOpen}
        onClose={() => setIsModalOpen(false)}
        config={(fullConfig || {}) as any}
        onChange={onFullConfigChange || (() => {})}
      />
    </div>
  )
}

/**
 * ProjectManagementLauncherWidget - Project management 모달 런처
 *
 * project_filter에서 사용되며, 프로젝트 파일과 폴더를 관리하는
 * 모달을 열 수 있는 버튼을 제공합니다.
 */
function ProjectManagementLauncherWidget({ fieldKey, schema, fullConfig, onFullConfigChange }: ProjectManagementLauncherWidgetProps) {
  const [isModalOpen, setIsModalOpen] = useState(false)

  const filesCount = fullConfig?.files?.length || 0
  const foldersCount = fullConfig?.folders?.length || 0
  const totalCount = filesCount + foldersCount

  return (
    <div>
      {/* 런처 버튼 */}
      <button
        type="button"
        onClick={() => setIsModalOpen(true)}
        className={clsx(
          'w-full flex items-center justify-between gap-3 px-4 py-3',
          'bg-gradient-to-r from-green-500/10 to-emerald-500/10',
          'border border-green-500/30 rounded-lg',
          'hover:from-green-500/20 hover:to-emerald-500/20 hover:border-green-500/50',
          'transition-all group'
        )}
      >
        <div className="flex items-center gap-3">
          <div className="p-2 bg-green-500/20 rounded-lg">
            <Settings size={18} className="text-green-400" />
          </div>
          <div className="text-left">
            <div className="text-sm font-medium text-ide-text">
              {schema.label || 'Project management'}
            </div>
            <div className="text-2xs text-ide-muted mt-0.5">
              {totalCount > 0 ? (
                <span>
                  {filesCount > 0 && <span>{filesCount}File</span>}
                  {filesCount > 0 && foldersCount > 0 && <span>, </span>}
                  {foldersCount > 0 && <span>{foldersCount}Folder</span>}
                </span>
              ) : (
                schema.description || 'Manage project files and folders'
              )}
            </div>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {totalCount > 0 && (
            <span className="px-2 py-0.5 bg-green-500/20 text-green-300 text-2xs rounded-full">
              {totalCount}
            </span>
          )}
          <ChevronRight size={16} className="text-ide-muted group-hover:text-ide-text transition-colors" />
        </div>
      </button>

      {/* Help */}
      {schema.helper && (
        <p className="mt-2 text-2xs text-ide-muted px-1">{schema.helper}</p>
      )}

      {/* Project management 모달 */}
      <ProjectManagementModal
        isOpen={isModalOpen}
        onClose={() => setIsModalOpen(false)}
        config={(fullConfig || {}) as any}
        onChange={(config) => {
          onFullConfigChange?.({
            ...(fullConfig || {}),
            files: config.files as FullConfig['files'],
            folders: config.folders as FullConfig['folders'],
          })
        }}
      />
    </div>
  )
}

export default FilterConfigRenderer
