/**
 * Parser for the `kait-secret` one-shot card.
 *
 * The payload names a destination and nothing else. The value the Owner types is never part of the
 * declaration: it is sealed in the browser against a per-offer key and never enters the transcript.
 * That is why this parser has no field for it — a card that could carry a secret in its own
 * declaration would put it into every later context window.
 *
 * Anything unexpected fails the whole block closed rather than rendering a card with a guessed
 * destination, because the destination is the claim the Owner is being asked to approve.
 */
import {
  MAX_SECRET_PAYLOAD_BYTES,
  SECRET_SURFACE_BLOCK_KEYS,
  SECRET_SURFACE_DESTINATION_KINDS,
  SECRET_SURFACE_DESTINATION_KEYS,
  SECRET_SURFACE_ENV_KEY_PATTERN,
  SECRET_SURFACE_LIMITS,
  SECRET_SURFACE_REQUIRED_BLOCK_KEYS,
  SECRET_SURFACE_REQUIRED_DESTINATION_KEYS,
  SECRET_SURFACE_WIRE_VERSION,
} from './secretSurfaceContract'

export interface SecretDestination {
  readonly kind: string
  readonly key: string
}

export interface SecretSurfaceBlock {
  readonly version: number
  readonly destination: SecretDestination
  readonly label?: string
  readonly hint?: string
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function onlyKeys(value: Record<string, unknown>, allowed: readonly string[]): boolean {
  return Object.keys(value).every((key) => allowed.includes(key))
}

function optionalText(value: unknown, maxLength: number): value is string | undefined {
  return value === undefined || (typeof value === 'string' && value.length <= maxLength)
}

function parseDestination(value: unknown): SecretDestination | null {
  if (!record(value) || !onlyKeys(value, SECRET_SURFACE_DESTINATION_KEYS)) return null
  if (!SECRET_SURFACE_REQUIRED_DESTINATION_KEYS.every((key) => key in value)) return null
  const { kind, key } = value
  if (typeof kind !== 'string' || !SECRET_SURFACE_DESTINATION_KINDS.includes(kind)) return null
  if (typeof key !== 'string') return null
  // The env key shape is checked here as well as on the server: a key the Owner never saw on the
  // card must not reach the environment, and a card is only honest if it shows the real key.
  if (kind === 'env' && !new RegExp(SECRET_SURFACE_ENV_KEY_PATTERN).test(key)) return null
  return { kind, key }
}

/** Parse a declaration for rendering, or null when it is not one this build can honour. */
export function parseSecretSurfaceForDisplay(code: string): SecretSurfaceBlock | null {
  if (typeof code !== 'string' || code.length > MAX_SECRET_PAYLOAD_BYTES) return null
  let payload: unknown
  try {
    payload = JSON.parse(code)
  } catch {
    return null
  }
  if (!record(payload) || !onlyKeys(payload, SECRET_SURFACE_BLOCK_KEYS)) return null
  if (!SECRET_SURFACE_REQUIRED_BLOCK_KEYS.every((key) => key in payload)) return null
  const { version, destination, label, hint } = payload
  if (version !== SECRET_SURFACE_WIRE_VERSION) return null
  const parsedDestination = parseDestination(destination)
  if (!parsedDestination) return null
  if (!optionalText(label, SECRET_SURFACE_LIMITS.label)) return null
  if (!optionalText(hint, SECRET_SURFACE_LIMITS.hint)) return null
  return { version, destination: parsedDestination, label, hint }
}

/** The destination as one line a person reads before typing, e.g. `env · AIEEV_API_KEY`. */
export function describeSecretDestination(destination: SecretDestination): string {
  return `${destination.kind} · ${destination.key}`
}
