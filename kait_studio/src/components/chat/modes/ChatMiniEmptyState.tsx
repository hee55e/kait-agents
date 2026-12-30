import { memo } from 'react'

import type { AIInstance } from '../../../api/aiCore.contract'
import { useTranslation } from '../../../locales'

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

export interface ChatMiniEmptyStateProps {
  currentAI: AIInstance | null
  onOpenAIControls: () => void
  onOpenConversationList: () => void
}

/**
 * 빈 대화의 중앙 자리.
 *
 * AI가 정해져 있으면 아무것도 그리지 않는다. 헤더가 이미 아바타·이름·세션 선택기를
 * 제공하고, 컴포저가 바로 아래에 있으므로 중앙에 덧붙일 것은 장식뿐이다.
 * ChatGPT·Claude의 새 대화도 비어 있다 — 빈 화면은 설명문이 아니라 첫 입력으로 채운다.
 *
 * AI가 없을 때만 두 링크를 남긴다. 그 상태에서는 헤더의 SessionSelector가 숨으므로
 * 이 두 곳이 대화 목록과 AI 선택으로 가는 유일한 입구다. 실제 공급이므로 정당하다.
 *
 * 프롬프트 칩은 두지 않는다. 맥락 없는 예시 문구는 AI가 이해하지 못했다.
 */
function ChatMiniEmptyState({
  currentAI,
  onOpenAIControls,
  onOpenConversationList,
}: ChatMiniEmptyStateProps) {
  const { t } = useTranslation()

  if (normalizeText(currentAI?.name).length > 0) return null

  return (
    <div className="flex min-h-full items-center justify-center px-5 py-6">
      <section className="chat-mini-empty-state w-full max-w-[19rem] text-center">
        <p className="text-[12.5px] leading-[1.65] text-ide-muted">
          {t('chatMini.empty.noAiTitle')}
        </p>
        <div className="mt-2 flex flex-wrap items-center justify-center gap-x-4 gap-y-1">
          <button
            type="button"
            onClick={onOpenAIControls}
            className="text-[12px] font-medium text-ide-text underline decoration-ide-border underline-offset-[3px] transition-colors hover:decoration-ide-text focus-visible:outline-none focus-visible:decoration-ide-text"
          >
            {t('chatMini.empty.actions.openControls')}
          </button>
          <button
            type="button"
            onClick={onOpenConversationList}
            className="text-[12px] font-medium text-ide-muted underline decoration-transparent underline-offset-[3px] transition-colors hover:text-ide-text hover:decoration-ide-border focus-visible:outline-none focus-visible:text-ide-text focus-visible:decoration-ide-text"
          >
            {t('chatMini.empty.actions.openConversations')}
          </button>
        </div>
      </section>
    </div>
  )
}

export default memo(ChatMiniEmptyState)
