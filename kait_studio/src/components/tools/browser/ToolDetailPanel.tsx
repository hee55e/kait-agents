import clsx from 'clsx'
import { X, Plus, ExternalLink, Info, Code, Database, ArrowLeft } from 'lucide-react'
import { shallow } from 'zustand/shallow'
import useStore from '../../../stores/useStore'
import type { BrowserTool, SchemaProperty } from '../../../stores/toolBrowserStore'
import EnvRequirements, { type EnvRequirementOption } from './EnvRequirements'

/** Component props */
interface ToolDetailPanelProps {
  tool: BrowserTool
  layout?: 'desktop' | 'mobile'
  onRequestBack?: () => void
  onRequestClose?: () => void
}

/** Schema field props */
interface SchemaFieldProps {
  name: string
  schema: SchemaProperty
  isRequired: boolean
}

interface ToolDetailPanelStoreSlice {
  setFocusedTool: (name: string | null) => void
  toolBrowserMode: 'browse' | 'select'
  pendingToolSelection: string[]
  toggleToolSelection: (toolName: string) => void
  openToolBuilder: (toolId?: string | null) => void
}

function deriveEnvRequirementOptions(tool: BrowserTool, fallbackEnvKeys: string[]): EnvRequirementOption[] {
  const inputProperties = tool.inputs?.properties || tool.definition?.inputs?.properties || tool.definition?.parameters?.properties || {}
  const authModeSchema = inputProperties.auth_mode
  const authModes = Array.isArray(authModeSchema?.enum)
    ? authModeSchema.enum.filter((value): value is string => typeof value === 'string')
    : []

  const toolProvider = tool.tool_provider || {}
  const authRequirements = (toolProvider as any).auth_mode_requirements || {}
  const metadata = tool.metadata || {}
  const connectorDisplayName = typeof (metadata as any).connector_display_name === 'string'
    ? (metadata as any).connector_display_name
    : undefined

  const options: EnvRequirementOption[] = []

  if (authModes.includes('vertex_service_account_json')) {
    const vertexRequirements = (authRequirements as any).vertex_service_account_json || {}
    const envKeys = Array.isArray(vertexRequirements.all_env_keys)
      ? vertexRequirements.all_env_keys.filter((value: unknown): value is string => typeof value === 'string')
      : fallbackEnvKeys.filter((key) => key.startsWith('GOOGLE_VERTEX_'))
    if (envKeys.length > 0) {
      options.push({
        id: 'vertex_service_account_json',
        label: connectorDisplayName || 'Vertex Connector',
        description: 'Use the registered Google Vertex AI connector variables.',
        envKeys,
        match: 'all',
      })
    }
  }

  if (authModes.includes('api_key') || options.length === 0) {
    const apiKeyRequirements = (authRequirements as any).api_key || {}
    const anyKeys = Array.isArray(apiKeyRequirements.any_env_keys)
      ? apiKeyRequirements.any_env_keys.filter((value: unknown): value is string => typeof value === 'string')
      : []
    const envKeys = anyKeys.length > 0
      ? anyKeys
      : fallbackEnvKeys.filter((key) => key.includes('API_KEY'))
    if (envKeys.length > 0) {
      options.push({
        id: 'api_key',
        label: 'API Key',
        description: 'Use one of the supported API key environment variables.',
        envKeys,
        match: 'any',
      })
    }
  }

  return options
}

/**
 * Tool Detail Panel - 우측 도구 상세 Info 패널
 */
function ToolDetailPanel({
  tool,
  layout = 'desktop',
  onRequestBack,
  onRequestClose,
}: ToolDetailPanelProps) {
  const {
    setFocusedTool,
    toolBrowserMode,
    pendingToolSelection,
    toggleToolSelection,
    openToolBuilder,
  } = useStore(
    (state) => ({
      setFocusedTool: (state as any).setFocusedTool,
      toolBrowserMode: (state as any).toolBrowserMode,
      pendingToolSelection: (state as any).pendingToolSelection,
      toggleToolSelection: (state as any).toggleToolSelection,
      openToolBuilder: (state as any).openToolBuilder,
    }),
    shallow,
  ) as ToolDetailPanelStoreSlice

  const isMobileLayout = layout === 'mobile'
  const isSelectMode = toolBrowserMode === 'select'
  const isSelected = pendingToolSelection.includes(tool.name)
  const sourceLabel = tool.source === 'custom'
    ? 'My Tool'
    : tool.source === 'mcp'
      ? 'MCP Tool'
      : 'System Tool'
  const sourceTone = tool.source === 'custom'
    ? 'text-emerald-300 bg-emerald-500/10 border-emerald-500/20'
    : tool.source === 'mcp'
      ? 'text-violet-300 bg-violet-500/10 border-violet-500/20'
      : 'text-blue-300 bg-blue-500/10 border-blue-500/20'

  const handleDismiss = () => {
    if (onRequestClose) {
      onRequestClose()
      return
    }
    setFocusedTool(null)
  }

  // Input 스키마
  const inputSchema = tool.inputs ||
    tool.definition?.inputs ||
    tool.definition?.parameters ||
    tool.definition?.input_schema ||
    {}
  const properties = inputSchema.properties || {}
  const required = inputSchema.required || []

  // 출력 스키마
  const outputSchema = tool.outputs || {}

  // 환경 변수 키 추출 - UTCP 정의에 따름
  const envKeys = (tool.env_keys as string[]) ||
    (tool.definition?.env_keys as string[]) ||
    (tool.tool_provider?.config?.env_keys as string[]) ||
    (tool as any).env_keys ||
    []
  const envRequirementOptions = deriveEnvRequirementOptions(tool, envKeys)

  return (
    <div className={clsx(
      'flex min-h-0 flex-col backdrop-blur-sm transition-all duration-300',
      isMobileLayout
        ? 'flex-1'
        : 'w-80 shrink-0 border-l border-ide-border z-10'
    )}>
      {/* Header */}
      <div className={clsx(
        'flex items-center justify-between border-b border-ide-border shrink-0',
        isMobileLayout ? 'px-4 py-4' : 'px-5 py-4'
      )}>
        <div className="flex min-w-0 items-center gap-2">
          {isMobileLayout && onRequestBack && (
            <button
              type="button"
              onClick={onRequestBack}
              className="flex h-9 w-9 items-center justify-center rounded-full border border-ide-border/70 bg-ide-bg text-ide-muted transition-colors hover:text-ide-text hover:bg-ide-hover"
              aria-label="Back to tool results"
            >
              <ArrowLeft size={16} />
            </button>
          )}
          <h3 className="truncate text-base font-semibold text-ide-text flex items-center gap-2">
            <Info size={16} className="text-ide-accent" />
            Tool Details
          </h3>
        </div>
        <button
          type="button"
          onClick={handleDismiss}
          className="text-ide-muted hover:text-ide-text bg-ide-bg hover:bg-ide-hover p-1.5 rounded-md transition-colors"
          aria-label={isMobileLayout ? 'Close tool details' : 'Close tool details panel'}
        >
          <X size={16} />
        </button>
      </div>

      {/* Content */}
      <div className={clsx(
        'flex-1 overflow-y-auto custom-scrollbar',
        isMobileLayout ? 'px-4 py-5 space-y-5' : 'p-5 space-y-6'
      )}>
        {/* Title & Description */}
        <div className="space-y-3">
          <h2 className={clsx('font-bold leading-tight text-ide-text', isMobileLayout ? 'text-2xl' : 'text-xl')}>
            {tool.displayName || tool.display_name || tool.name}
          </h2>
          <div className="flex flex-wrap gap-2">
            <span className={clsx(
              'rounded-md border px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider',
              sourceTone
            )}>
              {sourceLabel}
            </span>
            <span className="rounded-md border px-2 py-0.5 text-[10px] text-ide-accent font-medium uppercase tracking-wider">
              {tool.categoryPath || tool.category || 'GENERAL'}
            </span>
            {tool.source === 'custom' && (
              <span className="rounded-md bg-emerald-500/10 border border-emerald-500/20 px-2 py-0.5 text-[10px] text-emerald-300 font-medium uppercase tracking-wider">
                Owned by You
              </span>
            )}
          </div>
          <p className={clsx(
            'rounded-lg border border-ide-border/50 leading-relaxed',
            isMobileLayout ? 'p-3.5 text-[13px]' : 'p-3 text-sm'
          )}>
            {tool.description || 'No description available for this tool.'}
          </p>
        </div>

        {/* Technical Details */}
        {(tool.connectorId || tool.tool_provider?.provider_type) && (
          <div className={clsx('grid gap-3', isMobileLayout ? 'grid-cols-1' : 'grid-cols-2')}>
            {tool.connectorId && (
              <div className="rounded-lg border border-ide-border/50 bg-ide-bg p-2.5">
                <span className="mb-1 block text-[10px] font-semibold uppercase tracking-wider text-ide-muted">
                  {tool.source === 'mcp' ? 'MCP Server' : 'Connector'}
                </span>
                <div className="flex items-center gap-1.5 truncate font-mono text-xs text-ide-text">
                  <Database size={12} className="text-ide-accent" />
                  {tool.connectorDisplayName || tool.connectorId}
                </div>
              </div>
            )}
            {tool.tool_provider?.provider_type && (
              <div className="rounded-lg border border-ide-border/50 bg-ide-bg p-2.5">
                <span className="mb-1 block text-[10px] font-semibold uppercase tracking-wider text-ide-muted">Provider</span>
                <div className="flex items-center gap-1.5 truncate font-mono text-xs text-ide-text">
                  <Code size={12} className="text-green-400" />
                  {tool.tool_provider.provider_type}
                </div>
              </div>
            )}
          </div>
        )}

        {/* Environment Variables Requirement */}
        {envKeys.length > 0 && <EnvRequirements envKeys={envKeys} options={envRequirementOptions} />}

        {/* Input Schema */}
        {Object.keys(properties).length > 0 && (
          <div className="space-y-3">
            <h4 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-ide-muted">
              <span className="h-1.5 w-1.5 rounded-full bg-ide-accent" />
              Input Parameters
            </h4>
            <div className="space-y-3 pl-1">
              {Object.entries(properties).map(([name, schema]) => (
                <SchemaField
                  key={name}
                  name={name}
                  schema={schema as SchemaProperty}
                  isRequired={required.includes(name)}
                />
              ))}
            </div>
          </div>
        )}

        {/* Output Schema */}
        {outputSchema.properties && Object.keys(outputSchema.properties).length > 0 && (
          <div className="space-y-3">
            <h4 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-ide-muted">
              <span className="h-1.5 w-1.5 rounded-full bg-green-400" />
              Output Structure
            </h4>
            <div className="space-y-2 pl-1">
              {Object.entries(outputSchema.properties).map(([name, schema]) => (
                <SchemaField
                  key={name}
                  name={name}
                  schema={schema as SchemaProperty}
                  isRequired={false}
                />
              ))}
            </div>
          </div>
        )}

        {/* Tags */}
        {tool.tags && tool.tags.length > 0 && (
          <div className="pt-2">
            <div className="flex flex-wrap gap-1.5">
              {tool.tags.map((tag) => (
                <span
                  key={tag}
                  className="rounded-full border border-ide-border bg-ide-panel px-2 py-1 text-[10px] text-ide-muted transition-colors hover:bg-ide-hover"
                >
                  #{tag}
                </span>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Actions */}
      <div className={clsx(
        'shrink-0 border-t border-ide-border bg-ide-bg',
        isMobileLayout ? 'px-4 py-4' : 'p-4'
      )}>
        {isSelectMode ? (
          <button
            type="button"
            onClick={() => toggleToolSelection(tool.name)}
            className={clsx(
              'w-full rounded-lg py-2.5 text-sm font-medium flex items-center justify-center gap-2 transition-all',
              isSelected
                ? 'text-ide-accent border'
                : 'bg-ide-accent text-white'
            )}
          >
            {isSelected ? (
              <>
                <X size={16} strokeWidth={2.5} />
                Remove from Selection
              </>
            ) : (
              <>
                <Plus size={16} strokeWidth={2.5} />
                Add to Selection
              </>
            )}
          </button>
        ) : (
          <div className="space-y-2">
            {tool.source === 'custom' && tool.tool_id && (
              <button
                type="button"
                onClick={() => openToolBuilder(tool.tool_id!)}
                className="w-full btn-secondary rounded-lg border border-ide-border py-2.5 text-xs flex items-center justify-center gap-2 hover:bg-ide-hover"
              >
                <ExternalLink size={14} />
                Edit Configuration
              </button>
            )}

            <button
              type="button"
              onClick={async () => {
                const payload = JSON.stringify(tool.definition || tool, null, 2)
                try {
                  const blob = new Blob([payload], { type: 'application/json' })
                  const url = URL.createObjectURL(blob)
                  const popup = window.open(url, '_blank', 'noopener,noreferrer')
                  if (popup) {
                    setTimeout(() => URL.revokeObjectURL(url), 1000)
                    return
                  }
                  URL.revokeObjectURL(url)
                } catch {
                  // fall through to clipboard fallback
                }

                if (navigator.clipboard?.writeText) {
                  try {
                    await navigator.clipboard.writeText(payload)
                    return
                  } catch {
                    // fall through to visible failure path
                  }
                }

                window.alert('Unable to open or copy the JSON definition. Please allow popups or clipboard access and try again.')
              }}
              className="w-full btn-ghost rounded-lg py-2 text-xs text-ide-muted hover:text-ide-text hover:bg-ide-hover"
            >
              View JSON Definition
            </button>
          </div>
        )}
      </div>
    </div>
  )
}

/**
 * Helper component for rendering a schema field
 */
function SchemaField({ name, schema, isRequired }: SchemaFieldProps) {
  return (
    <div className="group">
      <div className="flex items-start justify-between">
        <div className="flex-1">
          <div className="flex items-center gap-2">
            <span className="text-xs font-mono font-medium text-ide-text">
              {name}
            </span>
            {isRequired && (
              <span className="rounded-sm bg-red-400/10 px-1 text-[9px] font-medium text-red-400">REQ</span>
            )}
            <span className="rounded-sm border border-ide-border bg-ide-panel px-1 font-mono text-[9px] text-ide-muted">
              {schema.type || 'any'}
            </span>
          </div>
          {schema.description && (
            <p className="mt-1 text-[11px] leading-snug text-ide-muted transition-all hover:line-clamp-none line-clamp-2">
              {schema.description}
            </p>
          )}
        </div>
      </div>
      {schema.enum && (
        <div className="mt-1.5 flex flex-wrap gap-1">
          {schema.enum.map((val) => (
            <span key={val} className="rounded border border-ide-border bg-ide-bg px-1.5 py-0.5 font-mono text-[9px]">
              "{val}"
            </span>
          ))}
        </div>
      )}
    </div>
  )
}

export default ToolDetailPanel
