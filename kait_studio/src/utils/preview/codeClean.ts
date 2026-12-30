/**
 * Code Cleaning Utilities
 *
 * Functions to transform TypeScript/React code for browser execution
 */

import type { LibraryConfig } from './types'

/**
 * Normalize raw artifact source before any runtime-specific handling.
 * Keeps module structure intact while repairing common tool-output escaping issues.
 */
export function normalizeCodeForPreview(code: string): string {
  return code
    // Auto-fix common syntax errors
    .replace(/\},\s*(\d+)\s*;(\s*(?:\n|$))/g, '}, $1);$2')
    .replace(/\}\);\s*(\d+)\);/g, '}, $1);')
    // Normalize over-escaped template literals that models often emit inside JSON tool args.
    .replace(/\\`/g, '`')
    .replace(/\\\$\{/g, '${')
    // Remove common omitted placeholders that break browser preview compilation
    .replace(/^\s*\/\/\s*omitted.*$/gim, '')
    .replace(/^\s*\(\s*omitted.*$/gim, '')
    .replace(/^\s*<[^>]+omitted.*$/gim, '')
    .replace(/^\s*\.\.\.\s*$/gm, '')
}

/**
 * Clean TypeScript/React code for browser execution
 * Removes imports, exports, type annotations, interfaces, etc.
 */
export function cleanCodeForBrowser(code: string): string {
  return normalizeCodeForPreview(code)
    // Remove ALL import statements including multi-line
    .replace(/import\s+[\s\S]*?\s+from\s+['"][^'"]+['"];?\s*/g, '')
    .replace(/import\s+['"][^'"]+['"];?\s*/g, '')
    // Remove type imports
    .replace(/import\s+type\s+[\s\S]*?\s+from\s+['"][^'"]+['"];?\s*/g, '')
    // Remove export keywords but keep code
    .replace(/export\s+default\s+/g, '')
    .replace(/export\s+(?:const|let|var|function|class|interface|type)\s+/g, (match) => {
      return match.replace('export ', '')
    })
    .replace(/^export\s+\{[^}]*\};?\s*$/gm, '')
    // Remove interface declarations
    .replace(/interface\s+\w+(?:<[^>]+>)?\s*(?:extends\s+[^{]+)?\{[\s\S]*?\n\}/g, '')
    // Remove type aliases
    .replace(/type\s+\w+(?:<[^>]+>)?\s*=\s*[\s\S]*?(?:;|\n(?=\n|const|let|var|function|class|import|export|$))/g, '')
    // Remove generic type parameters from function calls, including one nested generic level.
    .replace(/<(?:[^<>]|<[^<>]*>)+>(?=\s*\()/g, '')
    // Remove type assertions
    .replace(/\s+as\s+\w+(\x5B\])?(\s*\|\s*\w+)*(?![a-zA-Z])/g, '')
    // Clean up extra blank lines
    .replace(/\n\s*\n\s*\n/g, '\n\n')
}

const ENTRY_COMPONENT_NAMES = [
  'App',
  'MainApp',
  'Main',
  'Application',
  'Root',
  'Page',
  'Dashboard',
  'Preview',
  'Demo',
  'Example',
  'Widget',
  'View',
  'Screen',
  'Layout',
  'Editor',
  'Builder',
  'Generator',
  'Panel',
  'Container',
  'Card',
  'Component',
  'Home',
]

export function getDefinedComponentNames(code: string): string[] {
  const matches: Array<{ index: number; name: string }> = []
  const patterns = [
    /(?:const|let|var)\s+([A-Z][a-zA-Z0-9]*)\s*=/g,
    /function\s+([A-Z][a-zA-Z0-9]*)\s*\(/g,
    /class\s+([A-Z][a-zA-Z0-9]*)\s*(?:extends\s+[^{]+)?\{/g,
  ]

  patterns.forEach((pattern) => {
    let match
    while ((match = pattern.exec(code)) !== null) {
      matches.push({
        index: match.index,
        name: match[1],
      })
    }
  })

  matches.sort((left, right) => left.index - right.index)

  const names: string[] = []
  const seen = new Set<string>()
  matches.forEach(({ name }) => {
    if (seen.has(name)) return
    seen.add(name)
    names.push(name)
  })

  return names
}

export function orderDefinedComponentNames(definedNames: string[]): string[] {
  const preferredNames: string[] = []

  ENTRY_COMPONENT_NAMES.forEach((name) => {
    if (definedNames.includes(name) && !preferredNames.includes(name)) {
      preferredNames.push(name)
    }
  })

  ;[...definedNames].reverse().forEach((name) => {
    if (!preferredNames.includes(name)) {
      preferredNames.push(name)
    }
  })

  return preferredNames
}

/**
 * Extract component names from code for auto-exposure
 */
export function extractComponentNames(code: string): string[] {
  const foundNames = getDefinedComponentNames(code)
  const names = [...foundNames]
  ENTRY_COMPONENT_NAMES.forEach((name) => {
    if (!names.includes(name)) {
      names.push(name)
    }
  })
  return names
}

/**
 * Order component names for rendering.
 * Prefer conventional entry components first, then fall back to later definitions,
 * since generated artifacts usually declare helpers before the root app component.
 */
export function getPreferredComponentNames(code: string): string[] {
  const definedNames = getDefinedComponentNames(code)
  if (definedNames.length === 0) {
    return extractComponentNames(code)
  }
  return orderDefinedComponentNames(definedNames)
}

/**
 * Detect which libraries are used in the code
 */
export function detectLibraries(code: string): LibraryConfig {
  return {
    threeJs: code.includes("from 'three'") || code.includes('from "three"') || code.includes("from 'three/"),
    recharts: code.includes("from 'recharts'") || code.includes('from "recharts"'),
    lucide: code.includes("from 'lucide-react'") || code.includes('from "lucide-react"'),
    framerMotion: code.includes("from 'framer-motion'") ||
      code.includes('from "framer-motion"') ||
      code.includes("from 'motion'") ||
      code.includes('from "motion"') ||
      code.includes("from 'motion/react'") ||
      code.includes('from "motion/react"') ||
      code.includes("from 'motion/react-client'") ||
      code.includes('from "motion/react-client"'),
    zustand: code.includes("from 'zustand'") || code.includes('from "zustand"'),
    tailwind: true, // Always include Tailwind
  }
}

/**
 * Check if project uses external APIs that can't run in browser
 */
export function hasUnsupportedDependencies(code: string): boolean {
  return code.includes('@google/genai') ||
         code.includes("from 'openai'") ||
         code.includes('from "openai"') ||
         code.includes("from 'anthropic'") ||
         code.includes('from "anthropic"')
}
