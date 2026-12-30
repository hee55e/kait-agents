/**
 * Re-export shim — the parser is shared.
 *
 * The source of truth is `KAIT/kait_surface/src/secretSurface.ts`. This file exists only so the four
 * Studio modules that import it keep working unchanged.
 */
export * from '@kait/surface/secretSurface'
