/**
 * Re-export shim — the contract itself is shared.
 *
 * The source of truth is `KAIT/kait_surface/src/surfaceContract.ts`, consumed by every KAIT front
 * end through the `@kait/surface` alias. This file exists only so the 19 Studio modules that import
 * `./surfaceContract` keep working unchanged; new code should import `@kait/surface/surfaceContract`
 * directly.
 *
 * The declaration lives in one place on purpose. A second copy would let the two front ends disagree
 * about which preconditions a card needs, which is the drift the contract's own header warns about.
 */
export * from '@kait/surface/surfaceContract'
