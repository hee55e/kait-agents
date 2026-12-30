/**
 * Typed view of the `kait-choice` wire declaration.
 *
 * The declaration itself lives in `kait_os_main/contracts/choice_surface.json` because two runtimes
 * must read it: this parser and the backend system-prompt projection. A number written here would be
 * a constraint the JSON does not own, so the prompt could never learn it and the parser would reject
 * payloads the model was told to produce — a silent mismatch here is exactly how the prompt and the
 * parser drift apart.
 */
import raw from '../../kait_os_main/contracts/choice_surface.json'

export const CHOICE_SURFACE_LANGUAGE: string = raw.language
export const CHOICE_SURFACE_WIRE_VERSION: number = raw.wireVersion
export const MAX_CHOICE_PAYLOAD_BYTES: number = raw.maxPayloadBytes
export const CHOICE_SURFACE_MIN_OPTIONS: number = raw.minOptions
export const CHOICE_SURFACE_MAX_OPTIONS: number = raw.maxOptions
export const CHOICE_SURFACE_BLOCK_KEYS: readonly string[] = raw.blockKeys
export const CHOICE_SURFACE_REQUIRED_BLOCK_KEYS: readonly string[] = raw.requiredBlockKeys
export const CHOICE_SURFACE_OPTION_KEYS: readonly string[] = raw.optionKeys
export const CHOICE_SURFACE_REQUIRED_OPTION_KEYS: readonly string[] = raw.requiredOptionKeys
export const CHOICE_SURFACE_LIMITS = raw.limits
export const CHOICE_SURFACE_MULTI_SELECT_SEPARATOR: string = raw.multiSelectSeparator
export const CHOICE_SURFACE_MAX_RECOMMENDED: number = raw.maxRecommended

/** Default submit label per locale. The wire payload may override it; this is only the fallback. */
export const CHOICE_SURFACE_DEFAULT_SUBMIT_LABEL: Readonly<Record<string, string>> = raw.defaultSubmitLabel

/**
 * Reject a declaration this build cannot honour. Without this, a contract edit that renames a key
 * would leave the parser reading `undefined` and quietly rejecting every real payload.
 */
function assertContractIsReadable(): void {
  const missing = CHOICE_SURFACE_REQUIRED_BLOCK_KEYS.filter(
    (key) => !CHOICE_SURFACE_BLOCK_KEYS.includes(key),
  )
  if (missing.length > 0) {
    throw new Error(`choice_surface.json: required block keys are not declared: ${missing.join(', ')}`)
  }
  const missingOption = CHOICE_SURFACE_REQUIRED_OPTION_KEYS.filter(
    (key) => !CHOICE_SURFACE_OPTION_KEYS.includes(key),
  )
  if (missingOption.length > 0) {
    throw new Error(
      `choice_surface.json: required option keys are not declared: ${missingOption.join(', ')}`,
    )
  }
  for (const key of [...CHOICE_SURFACE_BLOCK_KEYS, ...CHOICE_SURFACE_OPTION_KEYS]) {
    if (!(key in raw.blockFieldTypes) && !(key in raw.optionFieldTypes)) {
      throw new Error(`choice_surface.json: key ${key} has no declared field type`)
    }
  }
  if (CHOICE_SURFACE_MIN_OPTIONS < 1 || CHOICE_SURFACE_MAX_OPTIONS < CHOICE_SURFACE_MIN_OPTIONS) {
    throw new Error('choice_surface.json: option bounds are not a usable range')
  }
}

assertContractIsReadable()
