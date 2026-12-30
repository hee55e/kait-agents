/**
 * ConnectorSettingsSurface — 커넥터 설정 표면의 단일 오너.
 *
 * manifest metadata.settings_panel + native policy config spec을 실제 설정 패널
 * 컴포넌트로 해석하는 스위치를 한 곳에 모은다. ConnectorDetailsModal(manage 모드)과
 * 바인딩 모드 인패널 상세(ConnectorBindingDetailPanel)가 같은 표면을 렌더하므로
 * 두 호스트 사이 드리프트가 구조적으로 불가능하다.
 */
import { SlidersHorizontal } from 'lucide-react'
import type { ConnectorProfileUseSiteContext } from '../../../stores/uiStore'
import ConnectorProfileUseSiteSettings from '../ConnectorProfileUseSiteSettings'

import SpecialConnectorUseSiteSettings from '../SpecialConnectorUseSiteSettings'

import AdminConnectorPanel from '../AdminConnectorPanel'
import AIManagerConnectorPanel from '../AIManagerConnectorPanel'
import AINetworkConnectorPanel from '../AINetworkConnectorPanel'
import BrowserConnectorPanel from '../BrowserConnectorPanel'
import FileSystemConnectorPanel from '../FileSystemConnectorPanel'
import MessengerConnectorPanel from '../MessengerConnectorPanel'
import GenerateConnectorSettingsSurface from './GenerateConnectorSettingsSurface'
import NativePolicyConfigPanel from '../NativePolicyConfigPanel'
import RealtimeConnectorPanel from '../RealtimeConnectorPanel'
import TerminalConnectorPanel from '../TerminalConnectorPanel'
import ToolManagerConnectorPanel from '../ToolManagerConnectorPanel'
import WorldConnectorPanel from '../WorldConnectorPanel'
import { useTranslation } from '../../../locales'
import { getNativePolicyConfigSpecForConnector } from './nativePolicyConfigContract'

import ToolAuthorizationEditor from './ToolAuthorizationEditor'

type AnyConnector = Record<string, any> | null | undefined

export type ConnectorSettingsSurfaceMode =
  | { kind: 'global' }
  | { kind: 'use_site'; context: ConnectorProfileUseSiteContext }
  | { kind: 'unavailable'; reason?: string }

interface ConnectorSettingsSurfaceProps {
  resolvedConnector: AnyConnector
  mode?: ConnectorSettingsSurfaceMode
}

interface ResolvedSettingsSurface {
  isNative: boolean
  settingsPanel: string | undefined
  nativePolicyConfigSpec: ReturnType<typeof getNativePolicyConfigSpecForConnector> | null
  hasNativePolicyConfigPanel: boolean
  hasSettingsPanel: boolean
}

export function resolveConnectorSettingsSurface(resolvedConnector: AnyConnector): ResolvedSettingsSurface {
  const metadata = (resolvedConnector?.metadata || {}) as Record<string, unknown>
  const resolvedConnectorType = resolvedConnector?.connector_type || resolvedConnector?.type || ''
  const isNative = resolvedConnectorType === 'native' || metadata?.ui_group === 'native'
  const settingsPanel = metadata?.settings_panel as string | undefined
  const nativePolicyConfigSpec = isNative ? getNativePolicyConfigSpecForConnector(resolvedConnector) : null
  const hasNativePolicyConfigPanel = Boolean(nativePolicyConfigSpec)
  const hasSettingsPanel = isNative && (
    hasNativePolicyConfigPanel ||
    settingsPanel === 'filesystem' ||
    settingsPanel === 'terminal' ||
    settingsPanel === 'messenger' ||
    settingsPanel === 'realtime' ||
    settingsPanel === 'admin' ||
    settingsPanel === 'generate' ||
    settingsPanel === 'world' ||
    settingsPanel === 'ai_manager' ||
    settingsPanel === 'ai_network' ||
    settingsPanel === 'tool_manager' ||
    settingsPanel === 'browser'
  )

  return { isNative, settingsPanel, nativePolicyConfigSpec, hasNativePolicyConfigPanel, hasSettingsPanel }
}

export function hasConnectorSettingsSurface(resolvedConnector: AnyConnector): boolean {
  return resolveConnectorSettingsSurface(resolvedConnector).hasSettingsPanel
}

export function ConnectorSettingsSurface({
  resolvedConnector,
  mode = { kind: 'global' },
}: ConnectorSettingsSurfaceProps) {
  const { t } = useTranslation()

  if (mode.kind === 'use_site') {
    const { settingsPanel, nativePolicyConfigSpec } = resolveConnectorSettingsSurface(resolvedConnector)
    // User grants are account-owned, never per-node overrides. Keep the
    // scope visible here; the per-processor tool binding remains separate.
    if (nativePolicyConfigSpec?.connectorId === 'native-user') {
      return (
        <div className="space-y-3" data-connector-settings-scope="account">
          <div className="px-3 pt-3 text-xs text-ide-muted">{t('nativeConnectors.user.accountScope')}</div>
          <NativePolicyConfigPanel spec={nativePolicyConfigSpec} embedded connector={resolvedConnector} />
        </div>
      )
    }
    if (settingsPanel === 'generate' || settingsPanel === 'world') {
      return (
        <SpecialConnectorUseSiteSettings
          connector={resolvedConnector}
          context={mode.context}
          domain={settingsPanel}
        />
      )
    }
    return <ConnectorProfileUseSiteSettings connector={resolvedConnector} context={mode.context} />
  }
  if (mode.kind === 'unavailable') {
    return (
      <div className="flex min-h-[200px] flex-col items-center justify-center rounded-xl border-2 border-dashed border-ide-border/50 m-2 px-6 text-center">
        <div className="mb-3 rounded-full border border-ide-border bg-ide-bg p-4">
          <SlidersHorizontal size={24} className="opacity-40" />
        </div>
        <p className="text-sm font-medium">AI-specific settings unavailable</p>
        <p className="mt-1 max-w-xl text-xs leading-relaxed opacity-70">
          {mode.reason || 'Open this Processor from an explicit AI graph node to edit sparse Processor or node Connector Profile changes. Standalone editing never falls back to global connector settings.'}
        </p>
      </div>
    )
  }

  const { settingsPanel, nativePolicyConfigSpec } = resolveConnectorSettingsSurface(resolvedConnector)
  const nativePolicyConfigSection = nativePolicyConfigSpec
    ? <NativePolicyConfigPanel spec={nativePolicyConfigSpec} embedded connector={resolvedConnector} />
    : null

  let connectorSettingsPanel = null
  if (settingsPanel === 'filesystem') connectorSettingsPanel = <FileSystemConnectorPanel embedded />
  else if (settingsPanel === 'terminal') connectorSettingsPanel = <TerminalConnectorPanel embedded connector={resolvedConnector} />
  else if (settingsPanel === 'messenger') connectorSettingsPanel = <MessengerConnectorPanel />
  else if (settingsPanel === 'realtime') connectorSettingsPanel = <RealtimeConnectorPanel embedded />
  else if (settingsPanel === 'admin') connectorSettingsPanel = nativePolicyConfigSection ? <>{nativePolicyConfigSection}<AdminConnectorPanel embedded /></> : <AdminConnectorPanel embedded />
  else if (settingsPanel === 'generate') connectorSettingsPanel = <GenerateConnectorSettingsSurface connector={resolvedConnector} />
  else if (settingsPanel === 'world') connectorSettingsPanel = nativePolicyConfigSection ? <>{nativePolicyConfigSection}<WorldConnectorPanel embedded connector={resolvedConnector} /></> : <WorldConnectorPanel embedded connector={resolvedConnector} />
  else if (settingsPanel === 'ai_manager') connectorSettingsPanel = <AIManagerConnectorPanel embedded />
  else if (settingsPanel === 'ai_network') connectorSettingsPanel = <AINetworkConnectorPanel embedded />
  else if (settingsPanel === 'tool_manager') connectorSettingsPanel = <ToolManagerConnectorPanel embedded />
  else if (settingsPanel === 'browser') connectorSettingsPanel = <BrowserConnectorPanel embedded connector={resolvedConnector} />
  else if (nativePolicyConfigSection) connectorSettingsPanel = nativePolicyConfigSection

  return (
    <div className="space-y-4">
      {connectorSettingsPanel || (
        <div className="flex flex-col items-center justify-center min-h-[160px] border-2 border-dashed border-ide-border/50 rounded-xl m-2">
          <div className="p-4 rounded-full bg-ide-bg border border-ide-border mb-3">
            <SlidersHorizontal size={24} className="opacity-40" />
          </div>
          <p className="text-sm font-medium">{t('connectorDetails.settings.noneTitle')}</p>
          <p className="text-xs opacity-70 mt-1">{t('connectorDetails.settings.noneDescription')}</p>
        </div>
      )}
      <ToolAuthorizationEditor connector={resolvedConnector as Record<string, unknown>} />
    </div>
  )
}
