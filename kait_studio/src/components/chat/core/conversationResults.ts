import type { ChatMessage, ConversationResultCard } from './types'

type ResultFields = Pick<ChatMessage, 'result' | 'results'>

export function collectConversationResults(...messages: ResultFields[]): ConversationResultCard[] {
  const cards = new Map<string, ConversationResultCard>()
  for (const message of messages) {
    for (const card of [...(message.results ?? []), message.result]) {
      if (card && !cards.has(card.descriptor.id)) cards.set(card.descriptor.id, card)
    }
  }
  return [...cards.values()]
}
