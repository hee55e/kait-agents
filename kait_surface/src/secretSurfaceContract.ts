/**
 * Typed view of the `kait-secret` wire declaration.
 *
 * The declaration lives in `kait_os_main/contracts/secret_surface.json` because two runtimes read
 * it: this parser and the backend system-prompt projection. A value written here instead would be
 * a constraint the JSON does not own, so the prompt could never learn it and the parser would
 * reject payloads the model was told to produce.
 */
import raw from '../../kait_os_main/contracts/secret_surface.json'

export const SECRET_SURFACE_LANGUAGE: string = raw.language
export const SECRET_SURFACE_WIRE_VERSION: number = raw.wireVersion
export const MAX_SECRET_PAYLOAD_BYTES: number = raw.maxPayloadBytes
export const SECRET_SURFACE_BLOCK_KEYS: readonly string[] = raw.blockKeys
export const SECRET_SURFACE_REQUIRED_BLOCK_KEYS: readonly string[] = raw.requiredBlockKeys
export const SECRET_SURFACE_DESTINATION_KEYS: readonly string[] = raw.destinationKeys
export const SECRET_SURFACE_REQUIRED_DESTINATION_KEYS: readonly string[] = raw.requiredDestinationKeys
export const SECRET_SURFACE_DESTINATION_KINDS: readonly string[] = raw.destinationKinds
export const SECRET_SURFACE_ENV_KEY_PATTERN: string = raw.envKeyPattern
export const SECRET_SURFACE_LIMITS = raw.limits

/**
 * Reject a declaration this build cannot honour. Without this, a contract edit that renames a key
 * would leave the parser reading `undefined` and quietly rejecting every real payload.
 */
function assertContractIsReadable(): void {
  const missing = SECRET_SURFACE_REQUIRED_BLOCK_KEYS.filter(
    (key) => !SECRET_SURFACE_BLOCK_KEYS.includes(key),
  )
  if (missing.length > 0) {
    throw new Error(`secret_surface.json: required block keys are not declared: ${missing.join(', ')}`)
  }
  const missingDestination = SECRET_SURFACE_REQUIRED_DESTINATION_KEYS.filter(
    (key) => !SECRET_SURFACE_DESTINATION_KEYS.includes(key),
  )
  if (missingDestination.length > 0) {
    throw new Error(
      `secret_surface.json: required destination keys are not declared: ${missingDestination.join(', ')}`,
    )
  }
  if (SECRET_SURFACE_DESTINATION_KINDS.length === 0) {
    throw new Error('secret_surface.json: no destination kind is declared, so no card could be honoured')
  }
}

assertContractIsReadable()
