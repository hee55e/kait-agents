/**
 * VoiceModePanel - 음성 모드 상태 표시 패널
 *
 * 음성 모드가 Enable되면 채팅 영역 상단에 표시되어
 * 현재 음성 상태를 시각적으로 보여줍니다.
 */
import { memo } from 'react'
import { Mic, MicOff, Loader2, Volume2, VolumeX, type LucideIcon } from 'lucide-react'
import clsx from 'clsx'
import type { VoiceSLOSummary } from '../../api/client'
import { useTranslation } from '../../locales'

/** Status color type */
type StatusColor = 'accent' | 'success' | 'error' | 'warning' | 'muted'

/** Status configuration */
interface StatusConfig {
  text: string
  icon: LucideIcon
  color: StatusColor
  showWaveform: boolean
  spinning?: boolean
  waveColor?: string
}

/** Waveform animation props */
interface WaveformAnimationProps {
  color?: 'accent' | 'success'
}

const formatMs = (value: number | null | undefined): string => {
  if (typeof value !== 'number' || Number.isNaN(value)) return '-'
  if (value >= 1000) return `${(value / 1000).toFixed(2)}s`
  return `${Math.round(value)}ms`
}

// 음파 애니메이션 컴포넌트
function WaveformAnimation({ color = 'accent' }: WaveformAnimationProps) {
  return (
    <div className="flex items-center justify-center gap-0.5 h-6">
      {[...Array(5)].map((_, i) => (
        <div
          key={i}
          className={clsx(
            'w-0.5 rounded-full animate-pulse',
            color === 'accent' ? 'bg-ide-accent' : 'bg-green-500'
          )}
          style={{
            height: '100%',
            animationDelay: `${i * 0.1}s`,
            animationDuration: '0.8s',
          }}
        />
      ))}
    </div>
  )
}

/** VoiceModePanel props */
export interface VoiceModePanelProps {
  isEnabled: boolean
  isListening: boolean
  isProcessing: boolean
  isSpeaking: boolean
  isSupported?: boolean
  error?: string | null
  onToggleMic?: () => void
  onStopAudio?: () => void
  continuousMode?: boolean
  transportMode?: 'none' | 'http' | 'websocket'
  voiceSLO?: VoiceSLOSummary | null
  liveTranscript?: string
}

function VoiceModePanel({
  isEnabled,
  isListening,
  isProcessing,
  isSpeaking,
  isSupported = true,
  error = null,
  onToggleMic,
  onStopAudio,
  continuousMode = true,
  transportMode = 'none',
  voiceSLO = null,
  liveTranscript = '',
}: VoiceModePanelProps) {
  const { t } = useTranslation()

  if (!isEnabled && !error) return null

  // 상태별 Settings
  const getStatusConfig = (): StatusConfig => {
    if (error) {
      return {
        text: error,
        icon: MicOff,
        color: 'error',
        showWaveform: false,
      }
    }
    if (!isSupported) {
      return {
        text: t('voicePanel.status.microphoneUnsupported'),
        icon: MicOff,
        color: 'warning',
        showWaveform: false,
      }
    }
    // Capture/playback are more specific user-facing clocks than the broader
    // request-processing lifecycle, so they must not be hidden by isProcessing.
    if (isListening) {
      return {
        text: t('voicePanel.status.listening'),
        icon: Mic,
        color: 'accent',
        showWaveform: true,
      }
    }
    if (isSpeaking) {
      return {
        text: t('voicePanel.status.speaking'),
        icon: Volume2,
        color: 'success',
        showWaveform: true,
        waveColor: 'success',
      }
    }

    if (isProcessing) {
      return {
        text: t('voicePanel.status.processing'),
        icon: Loader2,
        color: 'accent',
        showWaveform: false,
        spinning: true,
      }
    }
    return {
      text: continuousMode ? t('voicePanel.status.readyContinuous') : t('voicePanel.status.idle'),
      icon: Mic,
      color: 'muted',
      showWaveform: false,
    }
  }

  const config = getStatusConfig()
  const StatusIcon = config.icon
  const slo = isEnabled ? voiceSLO?.summary : null
  const showTransportPill = isEnabled || transportMode !== 'none'
  const transportLabel = transportMode === 'websocket'
    ? t('voicePanel.transport.websocket')
    : transportMode === 'http'
      ? t('voicePanel.transport.http')
      : t('voicePanel.transport.none')

  return (
    <div className="border-b border-ide-border backdrop-blur-sm">
      <div className="px-4 py-3">
        {/* 상태 표시 */}
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 flex-1">
            {/* 아이콘 */}
            <div
              className={clsx(
                'flex items-center justify-center w-8 h-8 rounded-full',
                config.color === 'accent' && '',
                config.color === 'success' && 'bg-green-500/20',
                config.color === 'error' && '',
                config.color === 'warning' && 'bg-amber-500/20',
                config.color === 'muted' && ''
              )}
            >
              <StatusIcon
                size={16}
                className={clsx(
                  config.color === 'accent' && 'text-ide-accent',
                  config.color === 'success' && 'text-green-500',
                  config.color === 'error' && 'text-ide-error',
                  config.color === 'warning' && 'text-amber-500',
                  config.color === 'muted' && 'text-ide-muted',
                  config.spinning && 'animate-spin'
                )}
              />
            </div>

            {/* 상태 텍스트 */}
            <span
              className={clsx(
                'text-sm font-medium',
                config.color === 'accent' && 'text-ide-accent',
                config.color === 'success' && 'text-green-500',
                config.color === 'error' && 'text-ide-error',
                config.color === 'warning' && 'text-amber-500',
                config.color === 'muted' && 'text-ide-muted'
              )}
            >
              {config.text}
            </span>

            {showTransportPill && (
              <span
                className={clsx(
                  'px-2 py-0.5 rounded-full border text-[10px] font-semibold',
                  transportMode === 'websocket' && 'text-emerald-400 border-emerald-500/30 bg-emerald-500/10',
                  transportMode === 'http' && 'text-amber-400 border-amber-500/30 bg-amber-500/10',
                  transportMode === 'none' && 'text-ide-muted border-ide-border'
                )}
              >
                {transportLabel}
              </span>
            )}

            {/* 음파 시각화 */}
            {config.showWaveform && (
              <WaveformAnimation color={(config.waveColor as 'accent' | 'success') || 'accent'} />
            )}
          </div>

          {/* 액션 버튼 */}
          <div className="flex items-center gap-2">
            {/* 재생 중지 버튼 */}
            {isSpeaking && onStopAudio && (
              <button
                onClick={onStopAudio}
                className="p-1.5 rounded-lg text-ide-error transition-colors"
                title={t('voicePanel.actions.stopPlayback')}
              >
                <VolumeX size={14} />
              </button>
            )}

            {/* 마이크 토글 / barge-in 버튼 */}
            {isEnabled && isSupported && onToggleMic && (
              <button
                onClick={onToggleMic}
                className={clsx(
                  'p-1.5 rounded-lg transition-colors',
                  isListening
                    ? 'bg-ide-error text-[color:var(--on-danger-fill)]'
                    : (isSpeaking || isProcessing)
                      ? 'bg-ide-accent/15 text-ide-accent'
                      : 'text-ide-accent'
                )}
                title={
                  isListening
                    ? t('voicePanel.actions.stopRecording')
                    : (isSpeaking || isProcessing)
                      ? t('voicePanel.actions.interruptAndSpeak')
                      : t('voicePanel.actions.startRecording')
                }
              >
                {isListening ? <MicOff size={14} /> : <Mic size={14} />}
              </button>
            )}
          </div>
        </div>

        {/* Assistant TTS playback follow-along; this is not user STT. */}
        {isSpeaking && liveTranscript && (
          <div className="mt-2 rounded-md border border-ide-border bg-ide-bg px-3 py-2">
            <div className="text-[10px] font-semibold uppercase tracking-wide text-ide-muted">{t('voicePanel.liveTranscript.title')}</div>
            <p className="mt-1 max-h-10 overflow-hidden text-xs text-ide-text">{liveTranscript}</p>
          </div>
        )}

        {/* 연속 모드 안내 */}
        {isEnabled && continuousMode && !error && !isProcessing && !isSpeaking && (
          <div className="mt-2 text-xs text-ide-muted text-center">
            🎙️ <span className="text-ide-accent">{t('voicePanel.continuousHint.mode')}</span>: {t('voicePanel.continuousHint.description')}
          </div>
        )}

        {slo && (
          <div className="mt-2 grid grid-cols-3 gap-2 text-[11px]">
            <div className="p-2 rounded-md bg-ide-bg border border-ide-border">
              <div className="text-ide-muted">{t('voicePanel.metrics.firstAudioP95')}</div>
              <div className="font-semibold text-ide-text">{formatMs(slo.first_audio?.p95_ms)}</div>
            </div>
            <div className="p-2 rounded-md bg-ide-bg border border-ide-border">
              <div className="text-ide-muted">{t('voicePanel.metrics.interruptP95')}</div>
              <div className="font-semibold text-ide-text">{formatMs(slo.interrupt_reflect?.p95_ms)}</div>
            </div>
            <div className="p-2 rounded-md bg-ide-bg border border-ide-border">
              <div className="text-ide-muted">{t('voicePanel.metrics.sttAverage')}</div>
              <div className="font-semibold text-ide-text">{formatMs(slo.stt_latency?.avg_ms)}</div>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

export default memo(VoiceModePanel)
