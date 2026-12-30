import { createSurfaceRegistry } from '@kait/surface/surfaceCatalog'
import { ATTACH_SURFACE_LANGUAGE } from '@kait/surface/attachSurfaceContract'
import { CHOICE_SURFACE_LANGUAGE } from '@kait/surface/choiceSurfaceContract'
import { RICH_MEDIA_LANGUAGE } from '@kait/surface/richMediaContract'
import { SECRET_SURFACE_LANGUAGE } from '@kait/surface/secretSurfaceContract'
import { UI_SURFACE_LANGUAGE } from '@kait/surface/uiSurfaceContract'

import AttachSurface from './AttachSurface'
import ChoiceSurface from './ChoiceSurface'
import LoginSurface from './LoginSurface'
import MediaSurface from './MediaSurface'
import SecretSurface from './SecretSurface'
import UiSurface from './UiSurface'

/**
 * Studio's binding of the shared surface catalog.
 *
 * The *declaration* — which fence languages are surfaces, how repeats resolve, which preconditions
 * gate a card — lives in `KAIT/kait_surface/src/surfaceCatalog.ts` and is shared with KAIT Chat.
 * Only the components are Studio's, because they carry Studio's localisation, API client and design
 * language.
 *
 * Keys are the contract constants, never literals: a language spelled twice here could stop matching
 * the parser and the prompt at once. `createSurfaceRegistry` throws if a declared surface has no
 * component, so a missing binding fails at module load instead of degrading into a raw code block.
 */
const registry = createSurfaceRegistry({
  [RICH_MEDIA_LANGUAGE]: MediaSurface,
  [ATTACH_SURFACE_LANGUAGE]: AttachSurface,
  'kait-login': LoginSurface,
  [SECRET_SURFACE_LANGUAGE]: SecretSurface,
  [CHOICE_SURFACE_LANGUAGE]: ChoiceSurface,
  [UI_SURFACE_LANGUAGE]: UiSurface,
})

/** The canonical list, bound to Studio's components. */
export const SURFACE_CATALOG = registry.catalog

/** Resolve a fence language to its surface, or undefined when the language is not a surface. */
export const resolveSurface = registry.resolveSurface

/**
 * Decide one occurrence. Re-exported from the shared module: the rule is not Studio's to own, and a
 * second implementation here is how two front ends start disagreeing about the same fence.
 */
export const resolveSurfaceDisposition = registry.resolveSurfaceDisposition

export type { SurfaceDisposition } from '@kait/surface/surfaceCatalog'
