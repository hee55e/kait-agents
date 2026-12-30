#!/usr/bin/env node

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)
const srcRoot = path.resolve(__dirname, '../src')

const sourceExtensions = new Set(['.ts', '.tsx'])
const testFilePattern = /\.(test|spec)\.[tj]sx?$/i

const POLICIES = [
  {
    id: 'streaming',
    target: 'components/chat/utils/streaming',
    allow: ['components/chat/utils/streaming/http.ts'],
    message: 'move fetch usage into src/components/chat/utils/streaming/http.ts',
  },
  {
    id: 'dashboard',
    target: 'components/dashboard',
    allowPrefix: ['components/dashboard/services/'],
    message: 'move fetch usage into src/components/dashboard/services/*',
  },
  {
    id: 'tool_call',
    target: 'components/chat/blocks/tool_call',
    allowPrefix: ['components/chat/blocks/tool_call/services/'],
    message: 'move fetch usage into src/components/chat/blocks/tool_call/services/*',
  },
  {
    id: 'gallery',
    target: 'components/gallery',
    allowPrefix: ['components/gallery/services/'],
    message: 'move fetch usage into src/components/gallery/services/*',
  },
  {
    id: 'viewport',
    target: 'components/viewport',
    allowPrefix: ['components/viewport/services/'],
    message: 'move fetch usage into src/components/viewport/services/*',
  },
  {
    id: 'hooks',
    target: 'hooks',
    message: 'move fetch usage out of hooks and into services/api client',
  },
  {
    id: 'binding',
    target: 'components/binding',
    message: 'move fetch usage into src/services/* or src/api/*',
  },
  {
    id: 'utils',
    target: 'utils',
    message: 'move network access into src/services/* or src/api/*',
  },
]

function collectSourceFiles(dir, result = []) {
  const entries = fs.readdirSync(dir, { withFileTypes: true })
  for (const entry of entries) {
    const fullPath = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      collectSourceFiles(fullPath, result)
      continue
    }

    const ext = path.extname(entry.name)
    if (!sourceExtensions.has(ext)) continue
    if (testFilePattern.test(entry.name)) continue
    result.push(fullPath)
  }
  return result
}

function normalizeRelativePath(filePath) {
  return path.relative(srcRoot, filePath).replaceAll(path.sep, '/')
}

function containsDirectFetch(source) {
  return /\bfetch\s*\(/.test(source)
}

function isAllowedByPolicy(relativePath, policy) {
  if (policy.allow?.includes(relativePath)) return true
  if (policy.allowPrefix?.some((prefix) => relativePath.startsWith(prefix))) return true
  return false
}

function evaluatePolicy(policy) {
  const targetDir = path.join(srcRoot, policy.target)
  if (!fs.existsSync(targetDir)) {
    return { violations: [], skipped: true }
  }

  const files = collectSourceFiles(targetDir)
  const violations = []

  for (const filePath of files) {
    const relativePath = normalizeRelativePath(filePath)
    if (isAllowedByPolicy(relativePath, policy)) continue

    const source = fs.readFileSync(filePath, 'utf8')
    if (!containsDirectFetch(source)) continue
    violations.push(`src/${relativePath}`)
  }

  return { violations, skipped: false }
}

function run() {
  let hasViolation = false

  for (const policy of POLICIES) {
    const result = evaluatePolicy(policy)
    if (result.skipped) continue

    if (result.violations.length === 0) {
      console.log(`[arch] ${policy.id} fetch boundary check passed`)
      continue
    }

    hasViolation = true
    console.error(`[arch] ${policy.id} fetch boundary violated:`)
    for (const file of result.violations) {
      console.error(`  - ${file}`)
    }
    console.error(`[arch] ${policy.message}`)
  }

  if (hasViolation) {
    process.exitCode = 1
  }
}

try {
  run()
} catch (error) {
  console.error(`[arch] fetch boundary check failed: ${error instanceof Error ? error.message : String(error)}`)
  process.exitCode = 1
}
