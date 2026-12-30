#!/usr/bin/env node

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)
const localesDir = path.resolve(__dirname, '../src/locales')
const srcDir = path.resolve(__dirname, '../src')

const localeFiles = ['ko.json', 'en.json']
const sourceExtensions = new Set(['.ts', '.tsx', '.js', '.jsx'])
const sourceExcludePatterns = [/\.test\.[tj]sx?$/i, /\.spec\.[tj]sx?$/i]

function loadLocale(localeFile) {
  const localePath = path.join(localesDir, localeFile)
  const raw = fs.readFileSync(localePath, 'utf8')
  return JSON.parse(raw)
}

function collectSourceFiles(dir, result = []) {
  const entries = fs.readdirSync(dir, { withFileTypes: true })
  for (const entry of entries) {
    const entryPath = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      collectSourceFiles(entryPath, result)
      continue
    }
    const extension = path.extname(entry.name)
    if (!sourceExtensions.has(extension)) continue
    if (sourceExcludePatterns.some((pattern) => pattern.test(entry.name))) continue
    result.push(entryPath)
  }
  return result
}

function flattenMessages(node, prefix = '', result = new Map()) {
  if (typeof node === 'string') {
    result.set(prefix, node)
    return result
  }

  if (!node || typeof node !== 'object' || Array.isArray(node)) {
    throw new Error(`Invalid locale value at "${prefix || '<root>'}"`)
  }

  for (const [key, value] of Object.entries(node)) {
    const nextPrefix = prefix ? `${prefix}.${key}` : key
    flattenMessages(value, nextPrefix, result)
  }

  return result
}

function extractInterpolationKeys(message) {
  const tokens = new Set()
  const regex = /{{\s*([a-zA-Z0-9_.-]+)\s*}}/g
  let match = regex.exec(message)
  while (match) {
    tokens.add(match[1])
    match = regex.exec(message)
  }
  return tokens
}

function formatList(values) {
  return values.map((value) => `  - ${value}`).join('\n')
}

function diffKeys(baseKeys, compareKeys) {
  return [...baseKeys].filter((key) => !compareKeys.has(key)).sort()
}

function collectTranslationKeyUsage(files) {
  const usage = new Map()
  const patterns = [
    /\bt\(\s*['"]([^'"]+)['"]/g,
    /\btranslate\(\s*['"]([^'"]+)['"]/g,
  ]

  for (const filePath of files) {
    const source = fs.readFileSync(filePath, 'utf8')
    const relativePath = path.relative(process.cwd(), filePath).replaceAll(path.sep, '/')
    for (const pattern of patterns) {
      pattern.lastIndex = 0
      let match = pattern.exec(source)
      while (match) {
        const key = match[1]
        if (!usage.has(key)) usage.set(key, new Set())
        usage.get(key).add(relativePath)
        match = pattern.exec(source)
      }
    }
  }
  return usage
}

function validate() {
  const locales = new Map()
  for (const fileName of localeFiles) {
    const localeId = fileName.replace('.json', '')
    const parsed = loadLocale(fileName)
    locales.set(localeId, flattenMessages(parsed))
  }

  const baseLocale = 'ko'
  const baseMap = locales.get(baseLocale)
  if (!baseMap) {
    throw new Error(`Base locale "${baseLocale}" not found`)
  }

  let hasError = false

  for (const [localeId, map] of locales.entries()) {
    const missing = diffKeys(new Set(baseMap.keys()), new Set(map.keys()))
    const extra = diffKeys(new Set(map.keys()), new Set(baseMap.keys()))

    if (missing.length > 0) {
      hasError = true
      console.error(`[i18n] ${localeId} is missing keys:\n${formatList(missing)}`)
    }
    if (extra.length > 0) {
      hasError = true
      console.error(`[i18n] ${localeId} has extra keys:\n${formatList(extra)}`)
    }
  }

  const localeIds = [...locales.keys()]
  const baseKeys = [...baseMap.keys()]

  for (const key of baseKeys) {
    const baseTokens = extractInterpolationKeys(baseMap.get(key) || '')
    for (const localeId of localeIds) {
      const localeMap = locales.get(localeId)
      if (!localeMap) continue
      const localeTokens = extractInterpolationKeys(localeMap.get(key) || '')

      const missingTokens = [...baseTokens].filter((token) => !localeTokens.has(token)).sort()
      const extraTokens = [...localeTokens].filter((token) => !baseTokens.has(token)).sort()

      if (missingTokens.length > 0 || extraTokens.length > 0) {
        hasError = true
        console.error(`[i18n] interpolation mismatch at "${key}" (${localeId})`)
        if (missingTokens.length > 0) {
          console.error(formatList(missingTokens.map((token) => `missing token: ${token}`)))
        }
        if (extraTokens.length > 0) {
          console.error(formatList(extraTokens.map((token) => `extra token: ${token}`)))
        }
      }
    }
  }

  const sourceFiles = collectSourceFiles(srcDir)
  const keyUsage = collectTranslationKeyUsage(sourceFiles)
  const localeKeySet = new Set(baseMap.keys())
  const missingRuntimeKeys = [...keyUsage.keys()]
    .filter((key) => !localeKeySet.has(key))
    .sort()

  if (missingRuntimeKeys.length > 0) {
    hasError = true
    const lines = missingRuntimeKeys.map((key) => {
      const refs = [...(keyUsage.get(key) || [])].slice(0, 3)
      return `${key} (${refs.join(', ')})`
    })
    console.error(`[i18n] runtime translation keys missing from locale:\n${formatList(lines)}`)
  }

  if (hasError) {
    process.exitCode = 1
    return
  }

  console.log(`[i18n] locale check passed (${localeFiles.join(', ')})`)
  console.log(`[i18n] total keys: ${baseMap.size}`)
}

try {
  validate()
} catch (error) {
  console.error(`[i18n] locale check failed: ${error instanceof Error ? error.message : String(error)}`)
  process.exitCode = 1
}
