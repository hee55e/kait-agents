import type { ReactNode } from 'react'

/**
 * What a card surface shows when it cannot (yet) render a card.
 *
 * Every surface faces the same two situations, and before this existed each one answered them
 * separately — three did it correctly and two returned `null`:
 *
 *  - **The payload is still arriving.** A fenced declaration reaches the renderer in pieces, so a
 *    half-written JSON body is the normal mid-stream state, not an error. Rendering nothing there
 *    blanks the reply until the payload happens to become valid, which reads to the Owner as "the
 *    card only appears after the response finishes".
 *  - **The payload will never parse.** Then the source stays inspectable instead of vanishing.
 *    Guessing at a half-written destination would be worse: the card would claim a destination the
 *    model never finished writing.
 *
 * Both outcomes are one rule — *never render a card you could not read, and never render nothing* —
 * so it lives here once. Each surface keeps its own `marker` attribute because tests and debugging
 * identify a surface by it.
 *
 * This stays app-local on purpose. The rule is shared (it is stated in `surfaceContract.ts`), but
 * the rendering is not: the classes below are Studio's design tokens, which do not exist in KAIT
 * Chat. Sharing the component would have produced an unstyled card in the other front end, and the
 * classes are the actual coupling — not the ten lines of logic.
 */
export interface SurfaceSourceFallbackProps {
  /** Attribute marking the unreadable state, e.g. `data-kait-secret-invalid`. */
  readonly marker: string
  /** Summary label for the disclosure, already localized by the caller. */
  readonly label: string
  readonly code: string
  /** Payload cap for the source preview; longer bodies are cut with an ellipsis. */
  readonly maxChars?: number
  /**
   * Shown instead of the source while the reply is still arriving. Omit for a surface that would
   * rather show the partial source than a waiting line.
   */
  readonly pending?: { readonly marker: string; readonly label: string } | null
}

export function SurfaceSourceFallback({
  marker,
  label,
  code,
  maxChars,
  pending,
}: SurfaceSourceFallbackProps): ReactNode {
  if (pending) {
    return (
      <p role="status" className="my-3 text-sm text-ide-muted" {...{ [pending.marker]: 'true' }}>
        {pending.label}
      </p>
    )
  }
  const shown = maxChars !== undefined && code.length > maxChars ? `${code.slice(0, maxChars)}\n…` : code
  return (
    <details className="my-3 max-w-full text-sm text-ide-muted" {...{ [marker]: 'true' }}>
      <summary className="cursor-pointer">{label}</summary>
      <pre className="mt-2 max-w-full overflow-auto whitespace-pre-wrap break-words rounded-lg bg-ide-bg p-3 text-xs">
        <code>{shown}</code>
      </pre>
    </details>
  )
}

export default SurfaceSourceFallback
