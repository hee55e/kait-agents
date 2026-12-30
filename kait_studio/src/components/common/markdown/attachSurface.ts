/**
 * Re-export shim — the parser is shared.
 *
 * The source of truth is `KAIT/kait_surface/src/attachSurface.ts`, which derives its constraints
 * from `kait_os_main/contracts/attach_surface.json` so the prompt and this parser cannot disagree.
 * This file exists for the same reason `richMedia.ts` does: Studio modules import their neighbours
 * by relative path, and new code should import `@kait/surface/attachSurface` directly.
 */
export * from '@kait/surface/attachSurface'
