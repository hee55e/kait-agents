import { memo, useState, useEffect, useCallback, useMemo, useRef, type CSSProperties, type FormEvent, type ChangeEvent, type MouseEvent } from 'react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import {
  Server,
  Plus,
  RefreshCw,
  Trash2,
  ChevronRight,
  Loader2,
  AlertCircle,
  Check,
  Terminal,
  Globe,
  Wrench,
  Play,
  X,
  ImagePlus,
  Upload,
  FileJson,
} from 'lucide-react'
import useStore from '../../stores/useStore'
import { useTranslation } from '../../locales'
import ExpandedEditorModal, { ExpandEditorButton } from '../common/ExpandedEditorModal'
import {
  uploadDataImageToAssetUrl,
  uploadImageFileToAssetUrl,
  validateImageFile,
} from '../../utils/imageAssetUpload'
import { toRenderableIconUrl } from '../../utils/iconUrlGuard'
import { MCP_SERVER_PRESETS } from './mcpServerPresets'
import {
  extractImportedMCPServers,
  normalizeImportedMCPServerConfig,
  type ServerConfig,
  type TransportType,
} from './serverConfig'

/** Auth type */
type AuthType = 'none' | 'bearer'

/** Server status */
type ServerStatus = 'connected' | 'disconnected'

/** MCP Tool */
interface MCPTool {
  id?: string
  name: string
  enabled?: boolean
}

/** MCP Server */
interface MCPServer {
  id: string
  name: string
  type: TransportType
  status: ServerStatus
  tools?: MCPTool[]
  icon_url?: string
}

/** Store state subset */
interface StoreState {
  mcpServers: MCPServer[]
  mcpLoading: boolean
  mcpError: string | null
  loadMCPServers: () => Promise<void>
  addMCPServer: (config: ServerConfig & { name: string }) => Promise<void>
  syncMCPServer: (serverId: string) => Promise<void>
  updateMCPServer: (serverId: string, updates: Record<string, unknown>) => Promise<void>
  removeMCPServer: (serverId: string) => Promise<void>
  clearMCPError: () => void
  testMCPConnection: (provider: { provider_type: string; config: { mcpServers: Record<string, ServerConfig> } }) => Promise<{ discovered_tools_count?: number }>
}

const selectAddServerFormStore = (state: StoreState) => ({
  addMCPServer: state.addMCPServer,
  testMCPConnection: state.testMCPConnection,
})

const selectMCPPanelStore = (state: StoreState) => ({
  mcpServers: state.mcpServers,
  mcpLoading: state.mcpLoading,
  mcpError: state.mcpError,
  loadMCPServers: state.loadMCPServers,
  clearMCPError: state.clearMCPError,
})

/** Transport icon props */
interface TransportIconProps {
  type: TransportType
}

/* Deterministic monogram identity for icon-less servers — same placeholder
   grammar as the connectors modal (hash → hue, initial letter). */
function monogramHue(seed: string): number {
  let hash = 0
  for (let index = 0; index < seed.length; index += 1) {
    hash = ((hash * 31) + seed.charCodeAt(index)) >>> 0
  }
  return hash % 360
}

function monogramStyle(seed: string): CSSProperties {
  return { '--mcp-mono-hue': String(monogramHue(seed)) } as CSSProperties
}

function monogramInitial(name: string): string {
  const trimmed = name.trim()
  return trimmed ? [...trimmed][0].toUpperCase() : 'M'
}

/**
 * Transport 타입 아이콘
 */
function TransportIcon({ type }: TransportIconProps) {
  switch (type) {
    case 'stdio':
      return <Terminal className="w-4 h-4" />
    case 'http':
    case 'sse':
      return <Globe className="w-4 h-4" />
    default:
      return <Server className="w-4 h-4" />
  }
}

/** AddServerForm props */
interface AddServerFormProps {
  onAdd?: () => void
  onCancel: () => void
}

/**
 * MCP 서버 Add 폼
 */
function AddServerForm({ onAdd, onCancel }: AddServerFormProps) {
  const { t } = useTranslation()
  const [transport, setTransport] = useState<TransportType>('sse')
  const [name, setName] = useState('')
  const [iconUrl, setIconUrl] = useState('')
  const [command, setCommand] = useState('')
  const [args, setArgs] = useState('')
  const [url, setUrl] = useState('')
  const [env, setEnv] = useState('')
  const [authType, setAuthType] = useState<AuthType>('none')
  const [authToken, setAuthToken] = useState('')
  const [importMode, setImportMode] = useState<'manual' | 'json'>('manual')
  const [jsonText, setJsonText] = useState('')
  const [jsonExpanded, setJsonExpanded] = useState(false)
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const fileInputRef = useRef<HTMLInputElement>(null)

  const { addMCPServer, testMCPConnection } = useStore(selectAddServerFormStore as any, shallow) as Pick<StoreState, 'addMCPServer' | 'testMCPConnection'>
  const normalizedIconUrl = iconUrl.trim()
  const previewIconUrl = (
    normalizedIconUrl &&
    !normalizedIconUrl.toLowerCase().startsWith('data:image/') &&
    normalizedIconUrl.length <= 4096
  ) ? normalizedIconUrl : ''
  const envRows = Math.min(8, Math.max(3, env.split('\n').filter(line => line.trim().length > 0).length + 1))

  const resolveIconUrl = useCallback(
    async (rawValue: string, fallbackName: string): Promise<string | undefined> => {
      const normalized = rawValue.trim()
      if (!normalized) return undefined
      if (!normalized.toLowerCase().startsWith('data:image/')) return normalized

      const uploadedAssetUrl = await uploadDataImageToAssetUrl(normalized)
      return uploadedAssetUrl
    },
    []
  )

  // Select image 핸들러
  const handleImageSelect = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return

    const validationError = validateImageFile(file)
    if (validationError) {
      setError(
        validationError.includes('10MB')
          ? t('mcpPanel.messages.imageSizeExceeded')
          : t('mcpPanel.messages.imageTypeUnsupported')
      )
      if (fileInputRef.current) fileInputRef.current.value = ''
      return
    }

    try {
      const uploadedAssetUrl = await uploadImageFileToAssetUrl(file)
      setIconUrl(uploadedAssetUrl)
      setError(null)
    } catch (err) {
      console.error('Image processing error:', err)
      setError(t('mcpPanel.messages.imageProcessingFailed'))
    } finally {
      if (fileInputRef.current) fileInputRef.current.value = ''
    }
  }

  const buildServerConfig = (): ServerConfig => {
    const config: ServerConfig = { transport }

    if (transport === 'stdio') {
      config.command = command.trim()
      config.args = args.split(/\s+/).filter(Boolean)
    } else {
      config.url = url.trim()
      config.auth_type = authType
      if (authType === 'bearer' && authToken.trim()) {
        config.auth_token = authToken.trim()
      }
    }

    // 환경변수 파싱
    if (env.trim()) {
      config.env = {}
      env.split('\n').forEach(line => {
        const [key, ...valueParts] = line.split('=')
        if (key?.trim()) {
          config.env![key.trim()] = valueParts.join('=').trim()
        }
      })
    }

    return config
  }

  const handleTest = async () => {
    setError(null)
    try {
      const serverConfig = buildServerConfig()
      const provider = {
        provider_type: 'mcp',
        config: {
          mcpServers: {
            [name || 'test_server']: serverConfig
          }
        }
      }
      const result = await testMCPConnection(provider)
      alert(t('mcpPanel.messages.connectionSuccess', { count: result.discovered_tools_count || 0 }))
    } catch (err) {
      const error = err as { response?: { data?: { detail?: string } }; message?: string }
      setError(error.response?.data?.detail || error.message || t('mcpPanel.messages.unknownError'))
    }
  }

  const handleJsonSubmit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)

    if (!jsonText.trim()) {
      setError(t('mcpPanel.messages.enterJsonContent'))
      return
    }

    setSubmitting(true)
    try {
      let parsed: any
      try {
        parsed = JSON.parse(jsonText)
      } catch (err) {
        throw new Error(t('mcpPanel.messages.invalidJsonFormat'))
      }

      const fallbackName = name.trim() || 'imported_server'
      const servers = extractImportedMCPServers(parsed, fallbackName)
      const serverNames = Object.keys(servers)

      if (serverNames.length === 0) {
        throw new Error(t('mcpPanel.messages.noServerSettings'))
      }

      for (const sName of serverNames) {
        const normalizedConfig = normalizeImportedMCPServerConfig(sName, servers[sName])
        const resolvedIconUrl = await resolveIconUrl(normalizedConfig.icon_url || '', sName)
        const serverConfig = resolvedIconUrl
          ? { ...normalizedConfig, icon_url: resolvedIconUrl }
          : normalizedConfig
        await addMCPServer(serverConfig)
      }

      onAdd?.()
    } catch (err) {
      const error = err as { response?: { data?: { detail?: string } }; message?: string }
      setError(error.response?.data?.detail || error.message || t('mcpPanel.messages.unknownError'))
    } finally {
      setSubmitting(false)
    }
  }

  const handleApplyPreset = useCallback((presetJson: string) => {
    setJsonText(presetJson)
    setError(null)
  }, [])

  const translatePresetKey = useCallback(
    (key: string) => t(key as Parameters<typeof t>[0]),
    [t]
  )

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()

    if (importMode === 'json') {
      return handleJsonSubmit(e)
    }

    setError(null)
    if (!name.trim()) {
      setError(t('mcpPanel.messages.enterServerName'))
      return
    }

    if (transport === 'stdio' && !command.trim()) {
      setError(t('mcpPanel.messages.enterCommand'))
      return
    }

    if (transport !== 'stdio' && !url.trim()) {
      setError(t('mcpPanel.messages.enterUrl'))
      return
    }

    setSubmitting(true)
    try {
      const resolvedIconUrl = await resolveIconUrl(iconUrl, name.trim())
      const serverConfig = {
        name: name.trim(),
        icon_url: resolvedIconUrl,
        ...buildServerConfig()
      }
      await addMCPServer(serverConfig)
      onAdd?.()
    } catch (err) {
      const error = err as { response?: { data?: { detail?: string } }; message?: string }
      setError(error.response?.data?.detail || error.message || t('mcpPanel.messages.unknownError'))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <form onSubmit={handleSubmit} className="mcp-add-form">
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-sm font-medium text-ide-text">{t('mcpPanel.form.newServerTitle')}</h3>
        <div className="mcp-segment-control mcp-segment-control--compact">
          <button
            type="button"
            onClick={() => {
              setImportMode('manual')
              setError(null)
            }}
            className={clsx(
              'mcp-segment-control-item',
              importMode === 'manual'
                ? 'mcp-segment-control-item--active'
                : 'mcp-segment-control-item--inactive'
            )}
          >
            {t('mcpPanel.form.manualInput')}</button>
          <button
            type="button"
            onClick={() => {
              setImportMode('json')
              setError(null)
            }}
            className={clsx(
              'mcp-segment-control-item',
              importMode === 'json'
                ? 'mcp-segment-control-item--active'
                : 'mcp-segment-control-item--inactive'
            )}
          >
            <FileJson className="w-3.5 h-3.5" />
            {t('mcpPanel.form.pasteJson')}
          </button>
        </div>
        <button
          type="button"
          onClick={onCancel}
          className="btn-icon-sm"
        >
          <X className="w-4 h-4" />
        </button>
      </div>

      {error && (
        <div className="mb-4 p-2 status-bg-error status-border-error border rounded status-text-error text-xs">
          {error}
        </div>
      )}

      {importMode === 'manual' ? (
        <div className="space-y-3">
          {/* 서버 아이콘 타일 & 이름 */}
          <div className="mcp-form-row">
            <div
              className="mcp-form-tile"
              onClick={() => fileInputRef.current?.click()}
              title={t('mcpPanel.form.icon')}
            >
              {previewIconUrl ? (
                <>
                  <img src={previewIconUrl} alt={t('mcpPanel.form.icon')} />
                  <div className="mcp-server-tile-overlay">
                    <Upload className="w-3.5 h-3.5 text-white" />
                    <div
                      className="p-0.5 hover:text-ide-error transition-colors"
                      onClick={(e) => {
                        e.stopPropagation()
                        setIconUrl('')
                      }}
                      title={t('mcpPanel.actions.removeIcon')}
                    >
                      <Trash2 className="w-3.5 h-3.5 text-white" />
                    </div>
                  </div>
                </>
              ) : name.trim() ? (
                <span className="mcp-monogram" style={monogramStyle(name)} aria-hidden="true">
                  {monogramInitial(name)}
                </span>
              ) : (
                <ImagePlus className="w-5 h-5" />
              )}
              <input
                ref={fileInputRef}
                type="file"
                accept=".png,.jpg,.jpeg,.svg,.gif,.webp"
                onChange={handleImageSelect}
                className="hidden"
                onClick={(e) => e.stopPropagation()}
              />
            </div>

            <div className="flex-1 min-w-0">
              <input
                type="text"
                value={name}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setName(e.target.value)}
                placeholder={t('mcpPanel.form.serverNamePlaceholder')}
                className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded text-sm text-ide-text placeholder:text-ide-muted focus:outline-none focus:border-ide-accent"
                aria-label={t('mcpPanel.form.serverName')}
              />
            </div>
          </div>

          {/* Transport Select */}
          <div>
            <label className="block text-xs text-ide-muted mb-1">{t('mcpPanel.form.transport')}</label>
            <div className="mcp-segment-control">
              {[
                { value: 'sse' as const, label: 'SSE', desc: t('mcpPanel.form.remoteServer') },
                { value: 'http' as const, label: 'HTTP', desc: t('mcpPanel.form.remoteServer') },
                { value: 'stdio' as const, label: 'STDIO', desc: t('mcpPanel.form.localProcess') },
              ].map((item) => (
                <button
                  key={item.value}
                  type="button"
                  onClick={() => setTransport(item.value)}
                  className={clsx(
                    'mcp-segment-control-item mcp-segment-control-item--compact',
                    transport === item.value
                      ? 'mcp-segment-control-item--active'
                      : 'mcp-segment-control-item--inactive'
                  )}
                  title={item.desc}
                >
                  <div className="flex items-center gap-1">
                    <TransportIcon type={item.value} />
                    <span>{item.label}</span>
                  </div>
                </button>
              ))}
            </div>
          </div>

          {/* stdio Settings */}
          {transport === 'stdio' && (
            <>
              <div>
                <label className="block text-xs text-ide-muted mb-1">{t('mcpPanel.form.command')}</label>
                <input
                  type="text"
                  value={command}
                  onChange={(e: ChangeEvent<HTMLInputElement>) => setCommand(e.target.value)}
                  placeholder={t('mcpPanel.form.commandPlaceholder')}
                  className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded text-sm text-ide-text placeholder:text-ide-muted focus:outline-none focus:border-ide-accent font-mono"
                />
              </div>
              <div>
                <label className="block text-xs text-ide-muted mb-1">{t('mcpPanel.form.arguments')}</label>
                <input
                  type="text"
                  value={args}
                  onChange={(e: ChangeEvent<HTMLInputElement>) => setArgs(e.target.value)}
                  placeholder={t('mcpPanel.form.argumentsPlaceholder')}
                  className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded text-sm text-ide-text placeholder:text-ide-muted focus:outline-none focus:border-ide-accent font-mono"
                />
              </div>
            </>
          )}

          {/* HTTP/SSE Settings */}
          {transport !== 'stdio' && (
            <div>
              <label className="block text-xs text-ide-muted mb-1">{t('mcpPanel.form.mcpServerUrl')}</label>
              <input
                type="url"
                value={url}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setUrl(e.target.value)}
                placeholder={t('mcpPanel.form.mcpServerUrlPlaceholder')}
                className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded text-sm text-ide-text placeholder:text-ide-muted focus:outline-none focus:border-ide-accent font-mono"
              />
            </div>
          )}

          {/* 고급 설정 — 아이콘 URL · 인증 · 환경 변수 */}
          <button
            type="button"
            onClick={() => setShowAdvanced((prev) => !prev)}
            className={clsx('mcp-adv-toggle', showAdvanced && 'is-open')}
            aria-expanded={showAdvanced}
          >
            <ChevronRight className="w-3 h-3" />
            {t('mcpPanel.form.advancedSettings')}
          </button>

          {showAdvanced && (
            <div className="mcp-adv-body">
              <div>
                <label className="block text-xs text-ide-muted mb-1">{t('mcpPanel.form.iconUrlPlaceholder')}</label>
                <input
                  type="url"
                  value={iconUrl}
                  onChange={(e: ChangeEvent<HTMLInputElement>) => setIconUrl(e.target.value)}
                  placeholder={t('mcpPanel.form.iconUrlPlaceholder')}
                  className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded text-xs text-ide-text placeholder:text-ide-muted focus:outline-none focus:border-ide-accent font-mono"
                />
              </div>

              {transport !== 'stdio' && (
                <>
                  <div>
                    <label className="block text-xs text-ide-muted mb-1">{t('mcpPanel.form.authentication')}</label>
                    <div className="mcp-segment-control mcp-segment-control--compact">
                      {[
                        { value: 'none' as const, label: t('mcpPanel.form.authNone') },
                        { value: 'bearer' as const, label: t('mcpPanel.form.authBearer') },
                      ].map((auth) => (
                        <button
                          key={auth.value}
                          type="button"
                          onClick={() => setAuthType(auth.value)}
                          className={clsx(
                            'mcp-segment-control-item mcp-segment-control-item--compact',
                            authType === auth.value
                              ? 'mcp-segment-control-item--active'
                              : 'mcp-segment-control-item--inactive'
                          )}
                        >
                          {auth.label}
                        </button>
                      ))}
                    </div>
                  </div>

                  {authType === 'bearer' && (
                    <div>
                      <label className="block text-xs text-ide-muted mb-1">{t('mcpPanel.form.bearerToken')}</label>
                      <input
                        type="password"
                        value={authToken}
                        onChange={(e: ChangeEvent<HTMLInputElement>) => setAuthToken(e.target.value)}
                        placeholder={t('mcpPanel.form.bearerTokenPlaceholder')}
                        className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded text-sm text-ide-text placeholder:text-ide-muted focus:outline-none focus:border-ide-accent font-mono"
                      />
                    </div>
                  )}
                </>
              )}

              <div>
                <label className="block text-xs text-ide-muted mb-1">{t('mcpPanel.form.environmentVariables')}</label>
                <textarea
                  value={env}
                  onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setEnv(e.target.value)}
                  placeholder={t('mcpPanel.form.environmentVariablesPlaceholder')}
                  rows={envRows}
                  className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded text-sm text-ide-text placeholder:text-ide-muted focus:outline-none focus:border-ide-accent font-mono resize-none"
                />
              </div>
            </div>
          )}

          {/* 프리셋 퀵 추가 — 클릭하면 JSON 모드로 프리필 */}
          <div className="mcp-preset-chips">
            <span className="mcp-preset-chips-label">{t('mcpPanel.presets.title')}</span>
            {MCP_SERVER_PRESETS.map((preset) => (
              <button
                key={preset.id}
                type="button"
                className="mcp-preset-chip"
                title={translatePresetKey(preset.descriptionKey)}
                onClick={() => {
                  setImportMode('json')
                  handleApplyPreset(preset.configJson)
                }}
              >
                <Plus className="w-3 h-3" />
                {translatePresetKey(preset.nameKey)}
              </button>
            ))}
          </div>
        </div>
      ) : (
        <div className="space-y-3">
          <div className="rounded-lg border border-ide-border bg-ide-panel p-3">
            <div className="mb-2 flex items-center justify-between">
              <p className="text-xs font-medium text-ide-text">{t('mcpPanel.presets.title')}</p>
              <span className="text-3xs text-ide-muted">{t('mcpPanel.presets.help')}</span>
            </div>
            <div className="space-y-2">
              {MCP_SERVER_PRESETS.map((preset) => (
                <button
                  key={preset.id}
                  type="button"
                  onClick={() => handleApplyPreset(preset.configJson)}
                  className="w-full rounded-md border border-ide-border px-3 py-2 text-left transition-colors hover:border-ide-accent/40 hover:bg-ide-bg"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-medium text-ide-text">{translatePresetKey(preset.nameKey)}</span>
                    <span className={clsx(
                      'rounded px-1.5 py-0.5 text-3xs font-medium',
                      preset.kind === 'production'
                        ? 'bg-emerald-500/15 text-emerald-300 border border-emerald-400/30'
                        : 'bg-sky-500/15 text-sky-300 border border-sky-400/30'
                    )}>
                      {preset.kind === 'production' ? t('mcpPanel.presets.badgeProduction') : t('mcpPanel.presets.badgeReference')}
                    </span>
                  </div>
                  <p className="mt-1 text-3xs text-ide-muted">{translatePresetKey(preset.descriptionKey)}</p>
                </button>
              ))}
            </div>
          </div>

          <div>
            <div className="mb-1 flex items-center justify-between gap-2">
              <label className="block text-xs text-ide-muted">{t('mcpPanel.form.mcpConfigJson')}</label>
              <ExpandEditorButton
                onClick={() => setJsonExpanded(true)}
                title={t('common.expandEditor')}
              />
            </div>
            <textarea
              value={jsonText}
              onChange={(e) => setJsonText(e.target.value)}
              placeholder={t('mcpPanel.form.jsonSample')}
              rows={12}
              className="w-full px-3 py-2 bg-ide-bg border border-ide-border rounded text-sm text-ide-text placeholder:text-ide-muted focus:outline-none focus:border-ide-accent font-mono resize-none"
            />
            <p className="text-3xs text-ide-muted mt-2">
              • {t('mcpPanel.form.jsonHelpDirectPaste')}<br />
              • {t('mcpPanel.form.jsonHelpBulkRegister')}</p>
          </div>
        </div>
      )}

      {/* 액션 버튼 */}
      <div className="flex justify-end gap-2 mt-4">
        {importMode === 'manual' && (
          <button
            type="button"
            onClick={handleTest}
            className="px-3 py-2 text-xs font-medium text-ide-text bg-ide-bg hover:bg-ide-hover border border-ide-border rounded transition-colors flex items-center gap-1"
          >
            <Play className="w-3 h-3" />
            {t('mcpPanel.buttons.test')}</button>
        )}
        <button
          type="submit"
          disabled={submitting}
          className="px-3 py-2 text-xs font-medium text-white bg-ide-accent hover:brightness-110 rounded transition-colors flex items-center gap-1 disabled:opacity-50"
        >
          {submitting ? (
            <Loader2 className="w-3 h-3 animate-spin" />
          ) : (
            <Plus className="w-3 h-3" />
          )}
          {importMode === 'json' ? t('mcpPanel.buttons.registerAll') : t('common.add')}
        </button>
      </div>

      <ExpandedEditorModal
        open={jsonExpanded}
        onClose={() => setJsonExpanded(false)}
        title={t('mcpPanel.form.mcpConfigJson')}
        subtitle={t('mcpPanel.form.jsonHelpBulkRegister')}
        closeLabel={t('common.close')}
      >
        <textarea
          value={jsonText}
          onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setJsonText(e.target.value)}
          rows={24}
          className="input h-full min-h-[420px] resize-none font-mono text-sm leading-relaxed"
        />
      </ExpandedEditorModal>
    </form>
  )
}

/** ServerCard props */
interface ServerCardProps {
  server: MCPServer
  expanded: boolean
  onToggle: (serverId: string) => void
  onSync: (serverId: string) => Promise<void>
  onRemove: (serverId: string) => Promise<void>
  onUpdate: (serverId: string, updates: any) => Promise<void>
}

const areToolsEqual = (prevTools: MCPTool[] | undefined, nextTools: MCPTool[] | undefined): boolean => {
  if (prevTools === nextTools) return true
  if (!prevTools || !nextTools) return !prevTools && !nextTools
  if (prevTools.length !== nextTools.length) return false
  for (let index = 0; index < prevTools.length; index += 1) {
    const prevTool = prevTools[index]
    const nextTool = nextTools[index]
    if (
      prevTool.id !== nextTool.id
      || prevTool.name !== nextTool.name
      || prevTool.enabled !== nextTool.enabled
    ) {
      return false
    }
  }
  return true
}

const areServerCardPropsEqual = (prev: ServerCardProps, next: ServerCardProps): boolean => {
  if (prev.expanded !== next.expanded) return false
  // ServerCard render identity is its visible server state plus expansion state.
  // MCPServersPanel supplies stable command dispatchers; comparing callback
  // identity here turns harmless parent/store action churn into full card renders.
  if (prev.server === next.server) return true
  return (
    prev.server.id === next.server.id
    && prev.server.name === next.server.name
    && prev.server.type === next.server.type
    && prev.server.status === next.server.status
    && prev.server.icon_url === next.server.icon_url
    && areToolsEqual(prev.server.tools, next.server.tools)
  )
}

// ... (ProtocolBadge component skipped)



/**
 * Protocol badge component
 */
function ProtocolBadge({ type }: { type: TransportType }) {
  const badgeClass = clsx(
    'mcp-protocol-badge',
    type === 'stdio' && 'mcp-protocol-badge--stdio',
    type === 'sse' && 'mcp-protocol-badge--sse',
    type === 'http' && 'mcp-protocol-badge--http'
  )
  return <span className={badgeClass}>{type.toUpperCase()}</span>
}

/**
 * MCP 서버 카드 - Service Node Design
 */
const ServerCard = memo(function ServerCard({ server, expanded, onToggle, onSync, onRemove, onUpdate }: ServerCardProps) {
  const { t } = useTranslation()
  const [syncing, setSyncing] = useState(false)
  const [removing, setRemoving] = useState(false)
  const [updating, setUpdating] = useState(false)
  const [imgError, setImgError] = useState(false)
  const [toolFilter, setToolFilter] = useState('')
  const fileInputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    setImgError(false)
  }, [server.icon_url])

  const filteredTools = useMemo(() => {
    const tools = server.tools ?? []
    const query = toolFilter.trim().toLowerCase()
    if (!query) return tools
    return tools.filter((tool) => tool.name.toLowerCase().includes(query))
  }, [server.tools, toolFilter])

  const handleToggle = useCallback(() => {
    onToggle(server.id)
  }, [onToggle, server.id])

  const handleSync = async (e: MouseEvent) => {
    e.stopPropagation()
    setSyncing(true)
    try {
      await onSync(server.id)
    } finally {
      setSyncing(false)
    }
  }

  const handleRemove = async (e: MouseEvent) => {
    e.stopPropagation()
    if (!confirm(t('mcpPanel.messages.deleteServerConfirm', { name: server.name }))) {
      return
    }
    setRemoving(true)
    try {
      await onRemove(server.id)
    } finally {
      setRemoving(false)
    }
  }

  const handleIconUpload = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return

    const validationError = validateImageFile(file)
    if (validationError) {
      alert(
        validationError.includes('10MB')
          ? t('mcpPanel.messages.imageSizeExceeded')
          : t('mcpPanel.messages.imageTypeUnsupported')
      )
      if (fileInputRef.current) fileInputRef.current.value = ''
      return
    }

    setUpdating(true)
    try {
      const iconUrl = await uploadImageFileToAssetUrl(file)
      await onUpdate(server.id, { icon_url: iconUrl })
    } catch (err) {
      console.error('Failed to update icon:', err)
      alert(t('mcpPanel.messages.failedToUpdateIcon'))
    } finally {
      setUpdating(false)
      // Reset input
      if (fileInputRef.current) fileInputRef.current.value = ''
    }
  }

  const handleIconRemove = async (e: MouseEvent) => {
    e.stopPropagation()
    if (!confirm(t('mcpPanel.messages.deleteIconConfirm'))) return

    setUpdating(true)
    try {
      await onUpdate(server.id, { icon_url: '' }) // Send empty string to clear
    } catch (err) {
      console.error('Failed to remove icon:', err)
    } finally {
      setUpdating(false)
    }
  }

  const triggerUpload = (e: MouseEvent) => {
    e.stopPropagation()
    fileInputRef.current?.click()
  }

  const isConnected = server.status === 'connected'
  const normalizedIconUrl = typeof server.icon_url === 'string' ? server.icon_url.trim() : ''
  const safeIconUrl = toRenderableIconUrl(normalizedIconUrl) || ''

  const showMonogram = !safeIconUrl || imgError

  return (
    <div
      className={clsx(
        'mcp-server-card',
        isConnected ? 'mcp-server-card--connected' : 'mcp-server-card--disconnected',
        expanded && 'mcp-server-card--expanded'
      )}
    >
      {/* 헤더 */}
      <div onClick={handleToggle} className="mcp-server-card-header group/card">
        {/* 서버 아이덴티티 타일 (아이콘/모노그램 + 상태 LED) */}
        <div
          className="mcp-server-tile"
          onClick={triggerUpload}
          title={t('mcpPanel.actions.changeIcon')}
        >
          {updating ? (
            <Loader2 className="w-3.5 h-3.5 animate-spin text-ide-muted" />
          ) : showMonogram ? (
            <>
              <span className="mcp-monogram" style={monogramStyle(server.name || server.id)} aria-hidden="true">
                {monogramInitial(server.name)}
              </span>
              <div className="mcp-server-tile-overlay">
                <Upload className="w-3 h-3 text-white" />
              </div>
            </>
          ) : (
            <>
              <img
                src={safeIconUrl}
                alt={server.name}
                className="mcp-server-tile-img"
                onError={() => setImgError(true)}
              />
              <div className="mcp-server-tile-overlay">
                <Upload className="w-3 h-3 text-white" />
                <div
                  className="p-0.5 hover:text-ide-error transition-colors"
                  onClick={handleIconRemove}
                  title={t('mcpPanel.actions.deleteIcon')}
                >
                  <X className="w-3 h-3 text-white" />
                </div>
              </div>
            </>
          )}
          <span
            className={clsx('mcp-led', isConnected ? 'mcp-led--connected' : 'mcp-led--disconnected')}
            title={server.status}
            aria-label={server.status}
          />
          <input
            ref={fileInputRef}
            type="file"
            accept=".png,.jpg,.jpeg,.svg,.gif,.webp"
            onChange={handleIconUpload}
            className="hidden"
            onClick={(e) => e.stopPropagation()}
          />
        </div>

        {/* 서버 Info */}
        <div className="mcp-server-info">
          <div className="mcp-server-title-row">
            <span className="mcp-server-name" title={server.name}>{server.name}</span>
          </div>
          <div className="mcp-server-meta">
            <ProtocolBadge type={server.type} />
            <span className="mcp-meta-separator" aria-hidden="true">•</span>
            <span
              className="mcp-tools-count"
              title={t('mcpPanel.meta.toolsCount', { count: server.tools?.length || 0 })}
            >
              {t('mcpPanel.meta.toolsCount', { count: server.tools?.length || 0 })}
            </span>
          </div>
        </div>

        {/* 액션 버튼 */}
        <div className="mcp-card-actions">
          <button
            onClick={handleSync}
            disabled={syncing}
            title={t('mcpPanel.actions.sync')}
          >
            <RefreshCw className={clsx('w-4 h-4', syncing && 'animate-spin')} />
          </button>
          <button
            onClick={handleRemove}
            disabled={removing}
            className="mcp-btn-danger"
            title={t('common.delete')}
          >
            {removing ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <Trash2 className="w-4 h-4" />
            )}
          </button>
        </div>

        <ChevronRight className={clsx('mcp-expand-chevron w-4 h-4', expanded && 'rotate-90')} />
      </div>

      {/* 도구 목록 */}
      {expanded && server.tools && server.tools.length > 0 && (
        <div className="mcp-tool-list">
          <div className="mcp-tool-list-inner">
            {server.tools.length > 10 && (
              <input
                type="text"
                value={toolFilter}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setToolFilter(e.target.value)}
                onClick={(e) => e.stopPropagation()}
                placeholder={t('mcpPanel.tools.filterPlaceholder')}
                className="mcp-tool-filter"
                aria-label={t('mcpPanel.tools.filterPlaceholder')}
              />
            )}
            <div className="mcp-tool-grid">
              {filteredTools.map((tool) => (
                <div key={tool.id || tool.name} className="mcp-tool-chip" title={tool.name}>
                  <Wrench className="w-3 h-3" />
                  <span className="mcp-tool-chip-name">{tool.name}</span>
                  {tool.enabled && (
                    <Check className="mcp-tool-chip-check w-3 h-3" />
                  )}
                </div>
              ))}
            </div>
            {filteredTools.length === 0 && (
              <p className="mcp-tool-empty">{t('mcpPanel.tools.noMatch')}</p>
            )}
          </div>
        </div>
      )}

      {/* 도구 없음 */}
      {expanded && (!server.tools || server.tools.length === 0) && (
        <div className="mcp-tool-list p-4">
          <p className="text-xs text-ide-muted text-center">
            {t('mcpPanel.messages.noRegisteredTools')}</p>
        </div>
      )}
    </div>
  )
}, areServerCardPropsEqual)

/**
 * MCPServersPanel
 * MCP 서버 관리 패널
 */
interface MCPServersPanelProps {
  width?: number
  onClose?: () => void
}

/**
 * MCPServersPanel
 * MCP 서버 관리 패널
 */
function MCPServersPanel({ width, onClose }: MCPServersPanelProps = {}) {
  const { t } = useTranslation()
  const {
    mcpServers,
    mcpLoading,
    mcpError,
    loadMCPServers,
    clearMCPError,
  } = useStore(selectMCPPanelStore as any, shallow) as Pick<StoreState, 'mcpServers' | 'mcpLoading' | 'mcpError' | 'loadMCPServers' | 'clearMCPError'>

  const [showAddForm, setShowAddForm] = useState(false)
  const [expandedServer, setExpandedServer] = useState<string | null>(null)

  const serverStats = useMemo(() => ({
    total: mcpServers.length,
    connected: mcpServers.reduce((count, server) => count + (server.status === 'connected' ? 1 : 0), 0),
    tools: mcpServers.reduce((count, server) => count + (server.tools?.length || 0), 0),
  }), [mcpServers])

  useEffect(() => {
    loadMCPServers()
  }, [loadMCPServers])

  const handleServerAdded = () => {
    setShowAddForm(false)
  }

  const handleToggleServer = useCallback((serverId: string) => {
    setExpandedServer((prev) => (prev === serverId ? null : serverId))
  }, [])

  const handleSyncServer = useCallback((serverId: string) => (
    (useStore.getState() as unknown as StoreState).syncMCPServer(serverId)
  ), [])

  const handleRemoveServer = useCallback((serverId: string) => (
    (useStore.getState() as unknown as StoreState).removeMCPServer(serverId)
  ), [])

  const handleUpdateServer = useCallback((serverId: string, updates: Record<string, unknown>) => (
    (useStore.getState() as unknown as StoreState).updateMCPServer(serverId, updates)
  ), [])

  return (
    <div className="mcp-panel mcp-panel-root flex flex-col overflow-hidden" style={{ height: '100%' }}>
      {/* 헤더 */}
      <div className="mcp-panel-header">
        <div className="mcp-panel-title min-w-0">
          <Server className="w-5 h-5 flex-shrink-0" />
          <h2 className="text-sm font-semibold text-ide-text truncate">{t('mcpPanel.title')}</h2>
          <div className="mcp-panel-stats">
            <span className="mcp-stat"><span className="mcp-stat-num">{serverStats.total}</span>{t('mcpPanel.stats.servers')}</span>
            <span className="mcp-stat"><span className="mcp-stat-num">{serverStats.tools}</span>{t('mcpPanel.stats.tools')}</span>
            <span className="mcp-stat"><span className="mcp-stat-num">{serverStats.connected}</span>{t('mcpPanel.stats.connected')}</span>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => loadMCPServers()}
            disabled={mcpLoading}
            className="btn-icon-sm"
            title={t('common.refresh')}
          >
            <RefreshCw className={clsx('w-4 h-4', mcpLoading && 'animate-spin')} />
          </button>
          <button
            onClick={() => setShowAddForm(true)}
            className="btn-icon-sm text-ide-accent"
            title={t('mcpPanel.actions.openAddServer')}
          >
            <Plus className="w-4 h-4" />
          </button>
        </div>
      </div>

      {/* 컨텐츠 */}
      <div className="mcp-panel-body flex-1 overflow-y-auto p-4 space-y-3">
        {/* 에러 표시 */}
        {mcpError && (
          <div className="flex items-start gap-2 p-3 status-bg-error status-border-error border rounded-lg">
            <AlertCircle className="w-4 h-4 status-text-error flex-shrink-0 mt-0.5" />
            <div className="flex-1">
              <p className="text-xs status-text-error">{mcpError}</p>
              <button
                onClick={clearMCPError}
                className="text-2xs status-text-error opacity-70 hover:opacity-100 underline mt-1"
              >
                {t('common.close')}
              </button>
            </div>
          </div>
        )}

        {/* 서버 Add 폼 */}
        {showAddForm && (
          <AddServerForm
            onAdd={handleServerAdded}
            onCancel={() => setShowAddForm(false)}
          />
        )}

        {/* 로딩 */}
        {mcpLoading && mcpServers.length === 0 && (
          <div className="flex items-center justify-center py-8">
            <Loader2 className="w-6 h-6 text-ide-accent animate-spin" />
          </div>
        )}

        {/* 서버 목록 */}
        {mcpServers.length > 0 ? (
          <div className="space-y-2 mcp-server-list">
            {mcpServers.map((server) => (
              <ServerCard
                key={server.id}
                server={server}
                expanded={expandedServer === server.id}
                onToggle={handleToggleServer}
                onSync={handleSyncServer}
                onRemove={handleRemoveServer}
                onUpdate={handleUpdateServer}
              />
            ))}
          </div>
        ) : (
          !mcpLoading && !showAddForm && (
            <div className="mcp-empty-state">
              <Server />
              <p>{t('mcpPanel.messages.noConnectedServers')}</p>
              <button onClick={() => setShowAddForm(true)}>
                {t('mcpPanel.buttons.addServer')}</button>
            </div>
          )
        )}
      </div>
    </div>
  )
}

export default memo(MCPServersPanel)
