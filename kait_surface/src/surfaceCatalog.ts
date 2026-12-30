import { ATTACH_SURFACE_LANGUAGE } from './attachSurfaceContract'
import { CHOICE_SURFACE_LANGUAGE } from './choiceSurfaceContract'
import { RICH_MEDIA_LANGUAGE } from './richMediaContract'
import { SECRET_SURFACE_LANGUAGE } from './secretSurfaceContract'
import { UI_SURFACE_LANGUAGE } from './uiSurfaceContract'
import type { BoundSurfaceEntry, SurfaceDeclaration } from './surfaceContract'

/**
 * The surface catalog — the single declaration point for assistant-declared card surfaces.
 *
 * This file is shared by every KAIT front end. What is shared is the *declaration*: which fence
 * languages are surfaces, how repeated occurrences are resolved, and which preconditions must hold
 * before a card may render. What is not shared is the *component*: each app renders a card with its
 * own localisation, its own API client and its own design language, so the component is injected.
 *
 * The split matters. If the metadata lived in each app, the two copies would drift and a fence the
 * prompt teaches would render in one front end and fall back in the other — the exact failure
 * `surfaceContract.ts` warns about. Keeping the declaration here means adding a surface still costs
 * one entry plus one component, and the entry is written once for all apps.
 *
 * Nothing here imports a UI framework. The component type is a type parameter, so the same file
 * compiles in two apps that have different design systems and different react copies.
 *
 * Only model-declared cards are registered. Derived projections and link rewrites are excluded on
 * purpose; see `surfaceContract.ts` for the boundary and the reason it holds.
 */

/**
 * The canonical declarations, in render order.
 *
 * Every app resolves surfaces from this list. An app that cannot render one of these languages must
 * say so explicitly by omitting it from its component map — `createSurfaceCatalog` throws rather
 * than silently dropping it, because a missing component would turn a declared card into a raw
 * JSON code block and look like a model error instead of a wiring error.
 */
export const SURFACE_DECLARATIONS: readonly SurfaceDeclaration[] = [
  {
    // The fence language is the contract's, not a second spelling of it: the parser and the prompt
    // both key off the same declaration, so a literal here could silently stop matching either.
    language: RICH_MEDIA_LANGUAGE,
    // A response may legitimately show several media layouts.
    selection: 'all',
    // Pictures are their own object beside the prose, not part of the sentence that announced them.
    placement: 'beside',
    requiresLoginScope: false,
    requiresSubmitChannel: false,
  },
  {
    // A file the model hands to the Owner. Registered as its own language rather than as another
    // `kait-media` layout because it is a different object: media is content to look at, an
    // attachment is something to open, save or send on. Folding it into the media layouts would
    // make one payload schema carry two identities.
    language: ATTACH_SURFACE_LANGUAGE,
    // A reply may hand over several files at once, and each is its own object.
    selection: 'all',
    // A received file is its own object beside the prose: the reference draws the PDF card outside
    // the bubble that mentions it, the same way it draws pictures.
    placement: 'beside',
    // Opening and downloading act on the Owner's machine, not on a site session, so no execution
    // identity is involved. This is deliberately not the login card's precondition.
    requiresLoginScope: false,
    // The actions are local: reveal a path, download a managed file. Neither types a message, so a
    // card that has no send channel still works. Requiring one would disable the card in exactly
    // the read-only views where a received file is most useful.
    requiresSubmitChannel: false,
  },
  {
    language: 'kait-login',
    // A reply may need sign-in for several sites at once. Each declaration is matched to its own
    // committed offer, so a second card is another destination, not a second authority claim.
    selection: 'all',
    requiresLoginScope: true,
    requiresSubmitChannel: false,
  },
  {
    // A one-shot value for one named destination. It needs execution identity for the same reason
    // the login card does: the write is made on behalf of this turn, so an unanchored fence must
    // fall back to text rather than render a card that could write to the Owner's environment.
    language: SECRET_SURFACE_LANGUAGE,
    // A reply may need several values (one per destination), and each is its own one-shot card.
    selection: 'all',
    requiresLoginScope: true,
    // Not a submit channel: a stored value steers the original execution from the server, the same
    // way the login card's save notice does. Typing a receipt here would put a message into the
    // transcript that the Owner never wrote.
    requiresSubmitChannel: false,
  },
  {
    // Same reason as kait-media: the language comes from the contract, not a second spelling.
    language: CHOICE_SURFACE_LANGUAGE,
    // `all`, not `write-once`: write-once needs a declaration source, and a card is not an
    // authority claim, so a duplicate is a model instruction violation rather than a security
    // event. The card's own one-shot state already stops a stale second answer. Declaring
    // write-once without a declaration source would suppress every card instead of the second one.
    selection: 'all',
    // Pressing an option only types text, so no execution identity is needed.
    requiresLoginScope: false,
    // But it does need a conversation to type into.
    requiresSubmitChannel: true,
  },
  {
    // Same reason as kait-media: the language comes from the contract, not a second spelling.
    language: UI_SURFACE_LANGUAGE,
    // A reply may legitimately show more than one control, and each is its own one-shot card.
    selection: 'all',
    // The card is a control the Owner operates, not part of the sentence that offered it. It is
    // also the only surface whose body is model-authored markup: keeping it out of the bubble means
    // the frame is never nested inside the prose box that quotes the same turn, so the card's own
    // layout and the bubble's padding cannot fight over the same width. `kait-choice` stays in the
    // bubble because its options *are* the answer to the question that asked them.
    placement: 'beside',
    // The fragment is untrusted model-authored HTML, so it never receives execution identity.
    requiresLoginScope: false,
    // But a card whose press would do nothing is not a card: it needs a conversation to type into.
    // This is the same precondition as kait-choice, because the press means the same thing.
    requiresSubmitChannel: true,
  },
]

/**
 * The surfaces drawn beside the bubbles rather than inside them.
 *
 * Derived from the declarations so it cannot disagree with them. A front end's segment splitter
 * reads this to decide which fences to lift out of the prose; hardcoding a language there is how the
 * second out-of-bubble surface would silently keep landing inside a bubble.
 */
export const BESIDE_SURFACE_LANGUAGES: readonly string[] = SURFACE_DECLARATIONS.filter(
  (entry) => entry.placement === 'beside',
).map((entry) => entry.language)

/**
 * The components an app supplies, keyed by fence language.
 *
 * A key that is not a declared surface is a wiring error: it means the app renders a card the
 * declaration does not know about, so the prompt would never teach the model to produce it.
 */
export type SurfaceComponentMap<C> = Readonly<Record<string, C>>

/**
 * Options for binding one app's components.
 *
 * `unrendered` exists because the declarations are shared while the components are not: a front end
 * may legitimately render a subset of the catalogue (a messenger draws a choice card long before it
 * draws a media layout). Without this, such an app could only satisfy the catalogue by shipping
 * components it does not want, or by silently omitting one — and the silent omission is the failure
 * this file exists to prevent.
 *
 * Naming a surface here is a *declaration*, not an omission: the app states which cards it does not
 * draw yet, so the fence still falls back to an inspectable code block and the gap is visible in
 * code review. Anything neither supplied nor declared still throws.
 */
export interface SurfaceCatalogOptions {
  readonly unrendered?: readonly string[]
}

/**
 * Bind an app's components to the shared declarations.
 *
 * Throws when a declared surface is neither supplied nor declared unrendered, when a component names
 * an undeclared surface, and when the two lists contradict each other. Failing loudly at module load
 * is the point: a silently missing component degrades into a raw code block at render time, which is
 * indistinguishable from a model error.
 */
export function createSurfaceCatalog<C>(
  components: SurfaceComponentMap<C>,
  options: SurfaceCatalogOptions = {},
): readonly BoundSurfaceEntry<C>[] {
  const declared = new Set(SURFACE_DECLARATIONS.map((entry) => entry.language))
  const unrendered = new Set(options.unrendered ?? [])

  // A name that is not a declared surface is a typo, and a typo here would silently disable the
  // missing-component check for the surface the app meant to name.
  const unknownUnrendered = [...unrendered].filter((language) => !declared.has(language))
  if (unknownUnrendered.length > 0) {
    throw new Error(
      `surface catalog: unrendered names undeclared surfaces: ${unknownUnrendered.join(', ')}`,
    )
  }
  // Supplying a component and declaring it unrendered are opposite statements. One of them is wrong,
  // and guessing which would either hide a working card or ship a dead one.
  const contradictory = [...unrendered].filter((language) => Boolean(components[language]))
  if (contradictory.length > 0) {
    throw new Error(
      `surface catalog: surfaces declared unrendered also have a component: ${contradictory.join(', ')}`,
    )
  }

  const missing = SURFACE_DECLARATIONS.filter(
    (entry) => !components[entry.language] && !unrendered.has(entry.language),
  ).map((entry) => entry.language)
  if (missing.length > 0) {
    throw new Error(
      `surface catalog: declared surfaces have no component in this app: ${missing.join(', ')}`,
    )
  }
  const undeclared = Object.keys(components).filter((language) => !declared.has(language))
  if (undeclared.length > 0) {
    throw new Error(
      `surface catalog: components supplied for undeclared surfaces: ${undeclared.join(', ')}`,
    )
  }
  // An unrendered surface is absent from the catalog, so `resolveSurface` returns undefined for it
  // and the dispatcher keeps the ordinary code block. That is the same visible outcome as a failed
  // precondition, which is correct: this app simply has no card for that language.
  return SURFACE_DECLARATIONS.filter((entry) => !unrendered.has(entry.language)).map((entry) => ({
    ...entry,
    Component: components[entry.language],
  }))
}

/**
 * What the dispatcher should do with one occurrence of a catalogued surface.
 *
 * `render`   - this occurrence is a surface; render it.
 * `fallback` - not a surface here at all (its declared precondition is absent), so the text stays
 *              inspectable as an ordinary code block.
 * `suppress` - it is a surface, but not this occurrence: an earlier one already claimed the turn.
 *              Render nothing rather than a second card.
 *
 * These are deliberately different outcomes. Collapsing `suppress` into `fallback` would leak the
 * raw payload of a rejected duplicate declaration; collapsing `fallback` into `suppress` would
 * silently swallow a fence that was never a surface.
 */
export type SurfaceDisposition = 'render' | 'fallback' | 'suppress'

/**
 * Decide one occurrence. This is the only place selection and scope preconditions are evaluated;
 * surfaces receive the outcome and must not re-derive it.
 *
 * Takes a `SurfaceDeclaration`, not a bound entry: the decision reads metadata only, so it works
 * before any app has supplied a component.
 */
export function resolveSurfaceDisposition(
  entry: SurfaceDeclaration,
  occurrence: { loginScope: unknown; submit: unknown; declaration: boolean },
): SurfaceDisposition {
  if (entry.requiresLoginScope && !occurrence.loginScope) return 'fallback'
  if (entry.requiresSubmitChannel && !occurrence.submit) return 'fallback'
  if (entry.selection === 'write-once' && !occurrence.declaration) return 'suppress'
  return 'render'
}

/** Resolve a fence language to its surface, or undefined when the language is not a surface. */
export function createSurfaceResolver<C>(
  catalog: readonly BoundSurfaceEntry<C>[],
): (language: string) => BoundSurfaceEntry<C> | undefined {
  const byLanguage = new Map(catalog.map((entry) => [entry.language, entry]))
  return (language: string) => byLanguage.get(language)
}

/** The catalog plus its resolver, bound once per app. */
export interface SurfaceRegistry<C> {
  readonly catalog: readonly BoundSurfaceEntry<C>[]
  readonly resolveSurface: (language: string) => BoundSurfaceEntry<C> | undefined
  readonly resolveSurfaceDisposition: typeof resolveSurfaceDisposition
  /** The surfaces this app declared it does not render. Empty for an app that renders all of them. */
  readonly unrendered: readonly string[]
}

/**
 * Build the whole surface registry for one app.
 *
 * Apps call this once at module scope and re-export the three names, so every consumer keeps
 * importing the same API it always did while the declaration stays shared.
 */
export function createSurfaceRegistry<C>(
  components: SurfaceComponentMap<C>,
  options: SurfaceCatalogOptions = {},
): SurfaceRegistry<C> {
  const catalog = createSurfaceCatalog(components, options)
  return {
    catalog,
    resolveSurface: createSurfaceResolver(catalog),
    resolveSurfaceDisposition,
    unrendered: [...(options.unrendered ?? [])],
  }
}
