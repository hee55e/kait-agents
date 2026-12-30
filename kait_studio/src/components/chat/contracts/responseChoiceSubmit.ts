import { createContext } from 'react'

/**
 * The channel a `kait-choice` card uses to become a user message.
 *
 * A card is not a protected action and hides no request: pressing an option types that option's
 * label into the composer and sends it, exactly as if the human had typed it. So the channel is
 * just the chat's ordinary send function, and its only requirement is that the card is rendered
 * inside a live conversation.
 *
 * `null` means no conversation is sending here (a document preview, a board, a corpus viewer, or a
 * fence the human composed themselves). The dispatcher then falls back to a plain code block rather
 * than rendering a card whose press would do nothing.
 */
export type ResponseChoiceSubmit = (text: string) => void | Promise<void>

export const ResponseChoiceSubmitContext = createContext<ResponseChoiceSubmit | null>(null)
