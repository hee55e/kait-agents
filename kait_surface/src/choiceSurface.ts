/**
 * Parser for the `kait-choice` wire contract.
 *
 * The constraints this enforces are declared in `choiceSurfaceContract.ts`. This file is the
 * behaviour; that file is the shape. Keep them apart: the prompt generator reads the declaration, so
 * a constraint written only here is invisible to the model that has to satisfy it.
 *
 * A card is not an authority claim. It carries option labels the model already wrote as text; the
 * only effect of pressing one is that its label is typed into the composer and sent. Nothing here
 * can grant a tool call, a navigation, or a protected action.
 */
import {
  CHOICE_SURFACE_BLOCK_KEYS,
  CHOICE_SURFACE_LIMITS,
  CHOICE_SURFACE_MAX_OPTIONS,
  CHOICE_SURFACE_MAX_RECOMMENDED,
  CHOICE_SURFACE_MIN_OPTIONS,
  CHOICE_SURFACE_OPTION_KEYS,
  CHOICE_SURFACE_WIRE_VERSION,
  MAX_CHOICE_PAYLOAD_BYTES,
} from './choiceSurfaceContract'

export interface ChoiceOption {
  readonly label: string
  readonly description?: string
  readonly icon?: string
  readonly meta?: string
  readonly recommended?: boolean
}

export interface ChoiceSurfaceBlock {
  readonly version: number
  readonly title?: string
  readonly multiSelect: boolean
  readonly submitLabel?: string
  readonly options: readonly ChoiceOption[]
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function optionalText(value: unknown, maxLength: number): value is string | undefined {
  return value === undefined || (typeof value === 'string' && value.length <= maxLength)
}

function nonblank(value: unknown, maxLength: number): value is string {
  return typeof value === 'string' && value.length <= maxLength && value.trim().length > 0
}

function onlyKeys(value: Record<string, unknown>, allowed: readonly string[]): boolean {
  return Object.keys(value).every((key) => allowed.includes(key))
}

function boundedList(value: unknown): value is unknown[] {
  return (
    Array.isArray(value) &&
    value.length >= CHOICE_SURFACE_MIN_OPTIONS &&
    value.length <= CHOICE_SURFACE_MAX_OPTIONS
  )
}

function parseOption(entry: unknown): ChoiceOption | null {
  if (!record(entry) || !onlyKeys(entry, CHOICE_SURFACE_OPTION_KEYS)) return null
  const { label, description, icon, meta, recommended } = entry
  if (!nonblank(label, CHOICE_SURFACE_LIMITS.label)) return null
  if (!optionalText(description, CHOICE_SURFACE_LIMITS.description)) return null
  if (!optionalText(icon, CHOICE_SURFACE_LIMITS.icon)) return null
  if (!optionalText(meta, CHOICE_SURFACE_LIMITS.meta)) return null
  if (recommended !== undefined && typeof recommended !== 'boolean') return null

  const option: ChoiceOption = { label }
  if (description !== undefined) (option as { description?: string }).description = description
  if (icon !== undefined) (option as { icon?: string }).icon = icon
  if (meta !== undefined) (option as { meta?: string }).meta = meta
  if (recommended === true) (option as { recommended?: boolean }).recommended = true
  return option
}

/** Invalid or incomplete blocks stay inspectable as text; never infer a visual role. */
export function parseChoiceSurfaceForDisplay(code: string): ChoiceSurfaceBlock | null {
  // JS string length is a cheap first bound before allocating a UTF-8 buffer.
  if (!code || code.length > MAX_CHOICE_PAYLOAD_BYTES) return null
  if (new TextEncoder().encode(code).byteLength > MAX_CHOICE_PAYLOAD_BYTES) return null

  let value: unknown
  try {
    value = JSON.parse(code)
  } catch {
    return null
  }
  if (!record(value) || !onlyKeys(value, CHOICE_SURFACE_BLOCK_KEYS)) return null

  const { version, title, multi_select: multiSelect, submit_label: submitLabel, options } = value
  if (version !== CHOICE_SURFACE_WIRE_VERSION) return null
  if (!optionalText(title, CHOICE_SURFACE_LIMITS.title)) return null
  if (multiSelect !== undefined && typeof multiSelect !== 'boolean') return null
  if (!optionalText(submitLabel, CHOICE_SURFACE_LIMITS.submitLabel)) return null
  if (submitLabel !== undefined && submitLabel.trim().length === 0) return null
  if (!boundedList(options)) return null

  const parsed: ChoiceOption[] = []
  for (const entry of options) {
    const option = parseOption(entry)
    if (!option) return null
    parsed.push(option)
  }

  // `recommended` is a claim that one option is the best next step. Two such claims contradict each
  // other, so the block is rejected rather than silently trusting the first one.
  const recommendedCount = parsed.filter((option) => option.recommended).length
  if (recommendedCount > CHOICE_SURFACE_MAX_RECOMMENDED) return null

  const block: ChoiceSurfaceBlock = {
    version: CHOICE_SURFACE_WIRE_VERSION,
    multiSelect: multiSelect === true,
    options: parsed,
  }
  if (title !== undefined) (block as { title?: string }).title = title
  if (submitLabel !== undefined) (block as { submitLabel?: string }).submitLabel = submitLabel
  return block
}
