import { useState, useEffect, useMemo, type MouseEvent } from 'react'
import { Bot, ChevronDown, Loader2, X, AlertCircle, Sparkles, Wrench, BrainCircuit, Check } from 'lucide-react'
import BlockRenderer from '../chat/BlockRenderer'
import { useTranslation } from '../../locales'

/** Response status type */
type ResponseStatus = 'initializing' | 'thinking' | 'generating' | 'tool_calling' | 'complete' | 'error' | 'cancelled'

/** Block data */
interface Block {
  type: string
  content?: string
  [key: string]: unknown
}

/** Response data */
interface AIResponse {
  status?: ResponseStatus
  loading?: boolean
  error?: string | null
  cancelled?: boolean
  toolName?: string
  blocks?: Block[]
}

/** Status display config */
interface StatusDisplay {
  icon: React.ReactNode
  text: string | null
  color: string
}

/** AIResponseNotification props */
export interface AIResponseNotificationProps {
  response: AIResponse | null
  expanded: boolean
  onToggle: () => void
  onClose?: () => void
}

/**
 * AIResponseNotification - Gallery 우상단 접힌 알림
 *
 * 눈에 띄지 않는 minimal UI:
 * - 기본 collapsed 상태
 * - 클릭 시 expand하여 전체 응답 표시
 * - 새 응답 시 잠시 표시 후 자동 fade
 * - 실시간 상태 표시 (initializing, thinking, generating, tool_calling, complete, error)
 * - blocks 기반 렌더링 (Personal 세션과 동일)
 */
function AIResponseNotification({ response, expanded, onToggle, onClose }: AIResponseNotificationProps) {
  const { t } = useTranslation()
  const [autoFade, setAutoFade] = useState(false)

  // 새 응답 Done 시 3초 후 자동 fade
  useEffect(() => {
    const hasContent = response?.blocks && response.blocks.length > 0
    if (hasContent && !response.loading) {
      setAutoFade(false)
      const timer = setTimeout(() => {
        if (!expanded) setAutoFade(true)
      }, 3000)
      return () => clearTimeout(timer)
    }
    return undefined
  }, [response?.blocks, response?.loading, expanded])

  // 상태별 텍스트와 아이콘 (memoized)
  const statusDisplay = useMemo((): StatusDisplay | null => {
    if (!response) return null

    const status = response.status || (response.loading ? 'thinking' : 'complete')

    switch (status) {
      case 'initializing':
        return {
          icon: <Loader2 size={12} className="animate-spin" />,
          text: t('gallery.aiResponse.status.initializing'),
          color: 'text-ide-muted',
        }
      case 'thinking':
        return {
          icon: <BrainCircuit size={12} className="animate-pulse" />,
          text: t('gallery.aiResponse.status.thinking'),
          color: 'text-ide-accent',
        }
      case 'generating':
        return {
          icon: <Sparkles size={12} className="animate-pulse" />,
          text: t('gallery.aiResponse.status.generating'),
          color: 'text-amber-400',
        }
      case 'tool_calling':
        return {
          icon: <Wrench size={12} className="animate-bounce" />,
          text: response.toolName
            ? t('gallery.aiResponse.status.usingToolName', { tool: response.toolName })
            : t('gallery.aiResponse.status.usingTool'),
          color: 'text-blue-400',
        }
      case 'complete':
        return {
          icon: <Check size={12} />,
          text: null, // Done 시 콘텐츠 미리보기 표시
          color: 'text-green-400',
        }
      case 'error':
        return {
          icon: <AlertCircle size={12} />,
          text: t('common.error'),
          color: 'text-red-400',
        }
      case 'cancelled':
        return {
          icon: <X size={12} />,
          text: t('gallery.aiResponse.status.cancelled'),
          color: 'text-ide-muted',
        }
      default:
        return {
          icon: <Loader2 size={12} className="animate-spin" />,
          text: t('gallery.aiResponse.status.processing'),
          color: 'text-ide-muted',
        }
    }
  }, [response?.status, response?.loading, response?.toolName, t])

  // 콘텐츠 미리보기 (blocks에서 content 타입 텍스트 추출)
  const contentPreview = useMemo(() => {
    if (!response?.blocks?.length) return null
    // content 타입 블록에서 텍스트 추출
    const contentBlocks = response.blocks.filter((b) => b.type === 'content')
    if (contentBlocks.length === 0) return null
    const fullContent = contentBlocks.map((b) => b.content || '').join('')
    const firstLine = fullContent.split('\n')[0]
    return firstLine.length > 60 ? firstLine.slice(0, 60) + '...' : firstLine
  }, [response?.blocks])

  // 응답이 없으면 렌더링 안함
  const hasBlocks = response?.blocks && response.blocks.length > 0
  if (!response || (!hasBlocks && !response.loading && !response.error)) {
    return null
  }

  // 마우스 오버 시 fade Clear
  const handleMouseEnter = () => setAutoFade(false)

  return (
    <div
      className={`gallery-ai-notification ${expanded ? 'expanded' : 'collapsed'} ${autoFade ? 'auto-fade' : ''}`}
      onClick={onToggle}
      onMouseEnter={handleMouseEnter}
    >
      {/* 헤더 (항상 표시) */}
      <div className="notification-header">
        <div className="flex items-center gap-2 min-w-0 flex-1">
          <Bot size={14} className="flex-shrink-0 text-ide-accent" />
          {response.loading ? (
            <span className={`flex items-center gap-1.5 ${statusDisplay?.color || 'text-ide-muted'}`}>
              {statusDisplay?.icon}
              <span className="truncate">{statusDisplay?.text || t('gallery.aiResponse.status.processing')}</span>
            </span>
          ) : response.error ? (
            <span className="flex items-center gap-1.5 text-red-400">
              <AlertCircle size={12} />
              {t('common.error')}
            </span>
          ) : response.cancelled ? (
            <span className="flex items-center gap-1.5 text-ide-muted">
              <X size={12} />
              {t('gallery.aiResponse.status.cancelled')}
            </span>
          ) : (
            <span className="truncate text-ide-text text-sm">
              {contentPreview}
            </span>
          )}
        </div>

        <div className="flex items-center gap-1 flex-shrink-0">
          <ChevronDown
            size={14}
            className={`text-ide-muted transition-transform duration-200 ${expanded ? 'rotate-180' : ''}`}
          />
          {expanded && (
            <button
              onClick={(e: MouseEvent) => {
                e.stopPropagation()
                onClose?.()
              }}
              className="p-1 rounded hover:bg-ide-hover text-ide-muted hover:text-ide-text"
            >
              <X size={12} />
            </button>
          )}
        </div>
      </div>

      {/* 확장된 내용 - blocks 기반 렌더링 */}
      {expanded && (
        <div className="notification-content" onClick={(e: MouseEvent) => e.stopPropagation()}>
          {response.error && !hasBlocks ? (
            <p className="text-red-400 text-sm">{response.error}</p>
          ) : hasBlocks ? (
            <div className="space-y-2">
              {response.blocks!.map((block, index) => (
                <BlockRenderer
                  key={`${block.type}-${index}`}
                  block={block}
                  isLast={index === response.blocks!.length - 1}
                  isStreaming={response.loading}
                />
              ))}
            </div>
          ) : response.loading ? (
            <div className="flex items-center gap-2 py-4 justify-center text-ide-muted">
              {statusDisplay?.icon}
              <span>{statusDisplay?.text || t('gallery.aiResponse.status.processing')}</span>
            </div>
          ) : null}
        </div>
      )}
    </div>
  )
}

export default AIResponseNotification
