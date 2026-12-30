/**
 * Surface contract — the single declaration point for assistant-declared card surfaces.
 *
 * A "surface" here is a card the model itself declares in a fenced block: the fence language
 * selects a payload schema, the payload is validated, and a native component renders it. Only
 * model-declared cards belong here. Two things that look similar are deliberately excluded:
 *
 *  - `kait-image-carousel` / `kait-citation-strip` are *derived projections*: `preprocess.ts`
 *    synthesizes them from image/citation runs. The model never declares them, so they are not
 *    surfaces and must not gain a catalog entry.
 *  - `kait-reveal` / `kait-file` are inline link rewrites. Their intent is surface-like but the
 *    implementation is link syntax; folding them in now would freeze that implementation as
 *    canonical. They stay out until they are rebuilt as real surfaces, then get removed.
 *
 * Adding a third card must cost exactly one catalog entry plus one component. If it costs more,
 * this abstraction has failed and should be fixed rather than worked around.
 *
 * This file is shared by every KAIT front end and therefore imports no UI framework. The component
 * a card renders is the app's own, so the entry is generic over it (`BoundSurfaceEntry`). Keeping
 * react out of here is what lets the same declaration compile in two apps with different design
 * systems and different react copies.
 */

export interface SurfaceLoginScope {
  sessionId: string
  executionId: string
  turnId?: string
}

/**
 * The channel a surface uses to become a user message. Structurally the chat's own send function:
 * a surface that has one can type text into the conversation the human is already in.
 */
export type SurfaceSubmitChannel = (text: string) => void | Promise<void>

export interface SurfaceRenderContext {
  /**
   * Present only when the assistant response renderer supplies execution identity. A fence
   * composed by the human (or an arbitrary Markdown block) never carries it, so a surface that
   * requires it cannot be spoofed from user text.
   */
  readonly loginScope: SurfaceLoginScope | null
  /**
   * Present only when the surface is rendered inside a live conversation. A card whose press would
   * do nothing is not a card, so a surface that requires it falls back to a plain code block.
   */
  readonly submit: SurfaceSubmitChannel | null
  /** True when the parser marked this occurrence as the declared one for the turn. */
  readonly declaration: boolean
  readonly deferHighlighting?: boolean
}

export interface SurfaceComponentProps {
  readonly code: string
  readonly ctx: SurfaceRenderContext
}

/**
 * The turn a surface's write is made on behalf of.
 *
 * The client mirror of the server's `TurnAnchor`. Two surfaces present authority claims to the
 * Owner — the login card drives a site session, the one-shot secret card writes a value to a named
 * destination — and both claims belong to *this turn*. Each used to re-derive that from `loginScope`
 * on its own, which is how one of them ended up discarding it entirely. A surface that needs the
 * turn reads it here; it does not decide for itself what execution identity means.
 */
export interface SurfaceTurnAnchor {
  readonly executionId: string
  readonly turnId?: string
}

/**
 * Read the turn anchor out of a surface context, or null when this occurrence has none.
 *
 * Null is not an error here: the catalog already fell back to a plain code block before rendering
 * a surface that requires scope. It is the answer for a surface that does not require one.
 */
export function surfaceTurnAnchor(ctx: SurfaceRenderContext): SurfaceTurnAnchor | null {
  const scope = ctx.loginScope
  if (!scope) return null
  return { executionId: scope.executionId, turnId: scope.turnId }
}

/**
 * How repeated declarations of the same surface within one response are resolved.
 *
 * `all` renders every occurrence. `write-once` renders only the declared occurrence, because a
 * second declaration would be a second authority claim for the same turn.
 */
export type SurfaceSelection = 'all' | 'write-once'

/**
 * One surface, declared without a component.
 *
 * This is the part every front end must agree on. It is pure data, so it can be shared verbatim:
 * a fence the prompt teaches renders in every app, or the two apps disagree about the same wire
 * language.
 */
export interface SurfaceDeclaration {
  /** Fence language that selects this surface, e.g. `kait-media`. */
  readonly language: string
  readonly selection: SurfaceSelection
  /**
   * When true, the surface renders only if the assistant response supplied execution identity.
   * Without it the fence falls back to a plain code block rather than rendering an unanchored card.
   */
  readonly requiresLoginScope: boolean
  /**
   * When true, the surface renders only inside a live conversation that can send on its behalf.
   * Without it the press would be inert, so the fence falls back to a plain code block.
   *
   * This is a different precondition from `requiresLoginScope` on purpose: a card that only types
   * text needs no execution identity, and demanding one would disable it in ordinary chat.
   */
  readonly requiresSubmitChannel: boolean
  /**
   * Where the card is drawn relative to the message bubbles.
   *
   * `bubble` (the default) keeps the card inside the bubble of the utterance that declared it: a
   * choice card belongs to the question that asked it, and a control belongs to the sentence that
   * offered it. The card is part of what was said.
   *
   * `beside` lifts the card out of the bubble and draws it as its own object next to the prose. That
   * is a different claim about what the card *is*: a media card and an attachment are objects the
   * Owner receives, not part of the sentence that announced them. The Owner's reference draws both
   * outside the bubble.
   *
   * The placement is declared here rather than hardcoded in one app's splitter because a second
   * front end must agree about where a card lands. It used to be a literal in KAIT Chat's segment
   * splitter, which meant adding a second out-of-bubble surface would have required editing the
   * splitter again — the abstraction failing at its third user.
   */
  readonly placement?: SurfacePlacement
}

/**
 * Where a surface is drawn relative to the bubbles of the message that declared it.
 *
 * See `SurfaceDeclaration.placement` for what each value means and why it is part of the shared
 * declaration rather than an app's rendering detail.
 */
export type SurfacePlacement = 'bubble' | 'beside'

/**
 * A declaration bound to one app's component.
 *
 * Generic over the component type so this file stays framework-free: Studio binds a react
 * `ComponentType`, and a future surface with a different renderer binds its own.
 */
export interface BoundSurfaceEntry<C = unknown> extends SurfaceDeclaration {
  readonly Component: C
}
