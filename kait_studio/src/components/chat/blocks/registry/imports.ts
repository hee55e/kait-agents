import type { ComponentType } from 'react'
import type { BlockManifest } from './types'

export interface ModuleWithDefault {
  default: ComponentType<unknown>
}

export const manifests = import.meta.glob('../*/manifest.json', {
  eager: true,
}) as Record<string, { default?: BlockManifest } | BlockManifest>

export const componentImports = import.meta.glob(
  [
    '../*/*.tsx',
    '!../*/*.test.tsx',
    '!../*/*.spec.tsx',
    '!../content/Markdown.tsx',
    '!../thinking/DynamicStyle.tsx',
    '!../thinking/MinimalStyle.tsx',
    '!../thinking/FoldingTraceIcon.tsx',
    '!../thinking/ReasoningTranslationControls.tsx',
    '!../error/*.tsx',
    '!../hitl_request/*.tsx',
    '!../native_tool_call/*.tsx',
    '!../parallel_container/*.tsx',
    '!../perception_log/*.tsx',
    '!../processor_start/*.tsx',

    '!../common/*.tsx',
  ]
) as Record<string, () => Promise<ModuleWithDefault>>

export const eagerComponents = import.meta.glob(
  [
    '../thinking/DynamicStyle.tsx',
    '../thinking/MinimalStyle.tsx',
    '../content/Markdown.tsx',
    '../error/*.tsx',
    '!../error/*.test.tsx',
    '!../error/*.spec.tsx',
    '../hitl_request/*.tsx',
    '!../hitl_request/*.test.tsx',
    '!../hitl_request/*.spec.tsx',
    '../native_tool_call/*.tsx',
    '!../native_tool_call/*.test.tsx',
    '!../native_tool_call/*.spec.tsx',
    '../parallel_container/*.tsx',
    '!../parallel_container/*.test.tsx',
    '!../parallel_container/*.spec.tsx',
    '../perception_log/*.tsx',
    '!../perception_log/*.test.tsx',
    '!../perception_log/*.spec.tsx',
    '../processor_start/*.tsx',
    '!../processor_start/*.test.tsx',
    '!../processor_start/*.spec.tsx',

  ],
  { eager: true }
) as Record<string, ModuleWithDefault>

export const CRITICAL_TYPES = new Set([
  'content',
  'thinking',
  'error',
  'hitl_request',
  'native_tool_call',
  'parallel_container',
  'perception_log',
  'processor_start',


  'tool_call',
  'tool_output',
  'visual_block',
])
