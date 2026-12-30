/**
 * Re-export shim — the parser is shared.
 *
 * The source of truth is `KAIT/kait_surface/src/richMedia.ts`. This file exists only so the nine
 * Studio modules that import `./richMedia` or `../richMedia` keep working unchanged; new code should
 * import `@kait/surface/richMedia` directly.
 */
export * from '@kait/surface/richMedia'
