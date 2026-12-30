/**
 * Re-export shim — the typed contract view is shared.
 *
 * The source of truth is `KAIT/kait_surface/src/choiceSurfaceContract.ts`, which reads
 * `kait_os_main/contracts/choice_surface.json`. This file exists only so Studio modules that import
 * it keep working unchanged.
 */
export * from '@kait/surface/choiceSurfaceContract'
