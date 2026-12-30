import clsx from 'clsx'
import { ChevronRight, MessagesSquare, Sparkles } from 'lucide-react'
import { memo } from 'react'

export interface ChatMiniAIManagementStripProps {
  createLabel: string
  conversationsLabel: string
  onCreateAI?: () => void
  onOpenConversationList?: () => void
  createDisabled?: boolean
  conversationsDisabled?: boolean
}

function ChatMiniAIManagementStrip({
  createLabel,
  conversationsLabel,
  onCreateAI,
  onOpenConversationList,
  createDisabled = false,
  conversationsDisabled = false,
}: ChatMiniAIManagementStripProps) {
  const createInactive = createDisabled || !onCreateAI
  const conversationsInactive = conversationsDisabled || !onOpenConversationList

  return (
    <section aria-label="AI management actions" className="chat-mini-ai-management-section">
      <div className="chat-mini-ai-management-grid">
        <button
          type="button"
          onClick={createInactive ? undefined : onCreateAI}
          disabled={createInactive}
          className={clsx(
            'chat-mini-ai-management-button chat-mini-ai-management-button--primary group inline-flex min-w-0 items-center text-left transition-colors',
            createInactive && 'chat-mini-ai-management-button--disabled'
          )}
        >
          <Sparkles size={15} className="chat-mini-ai-management-button__icon" aria-hidden="true" />
          <span className="min-w-0 flex-1 truncate">{createLabel}</span>
          {!createInactive ? <ChevronRight size={14} className="chat-mini-ai-management-button__chevron" aria-hidden="true" /> : null}
        </button>

        <button
          type="button"
          onClick={conversationsInactive ? undefined : onOpenConversationList}
          disabled={conversationsInactive}
          className={clsx(
            'chat-mini-ai-management-button chat-mini-ai-management-button--secondary group inline-flex min-w-0 items-center text-left transition-colors',
            conversationsInactive && 'chat-mini-ai-management-button--disabled'
          )}
        >
          <MessagesSquare size={15} className="chat-mini-ai-management-button__icon" aria-hidden="true" />
          <span className="min-w-0 flex-1 truncate">{conversationsLabel}</span>
          {!conversationsInactive ? <ChevronRight size={14} className="chat-mini-ai-management-button__chevron" aria-hidden="true" /> : null}
        </button>
      </div>
    </section>
  )
}

export default memo(ChatMiniAIManagementStrip)
