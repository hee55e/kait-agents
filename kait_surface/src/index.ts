/**
 * The shared surface package.
 *
 * Two KAIT front ends — KAIT Studio and KAIT Chat — render the same assistant-declared cards. What
 * they share is the wire contract, the parsers and the declaration of which fences are surfaces.
 * What they do not share is the component: each app renders a card with its own localisation, API
 * client and design language, so `createSurfaceRegistry` takes the components as an argument.
 *
 * Nothing here imports a UI framework. That is what lets one copy compile in both apps, which have
 * different react versions and different design systems.
 */

export * from './surfaceContract'
export * from './surfaceCatalog'
export * from './richMediaContract'
export * from './richMedia'
export * from './attachSurfaceContract'
export * from './attachSurface'
export * from './choiceSurfaceContract'
export * from './choiceSurface'
export * from './secretSurfaceContract'
export * from './secretSurface'
export * from './uiSurfaceContract'
