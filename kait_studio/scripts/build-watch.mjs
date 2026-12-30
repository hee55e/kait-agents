#!/usr/bin/env node
/**
 * Persistent production build watcher for the tailnet mobile surface.
 *
 * Why this exists: the mobile site is served from `dist/` by the
 * `mobileProductionSurface` Vite plugin, so a frontend edit is invisible on the
 * phone until `dist` is rebuilt. Running `npm run build` by hand after every edit
 * costs ~4 minutes and is easy to forget.
 *
 * Two environment values are required and cannot be set inside this process
 * (V8 heap flags are read before user code runs), so they are applied to the
 * child process:
 *   NODE_OPTIONS=--max-old-space-size=8192  - the default ~4GB heap OOMs during
 *                                             chunk rendering on this repo.
 *   KAIT_BUILD_KEEP_OUT_DIR=true            - never empty `dist/` mid-rebuild;
 *                                             the tailnet surface serves it live
 *                                             and emptying it 503s the phone.
 *
 * Usage: npm run build:watch
 */
import { spawn } from 'node:child_process'
import { readdirSync, readFileSync, statSync, unlinkSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const studioRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const viteBin = path.join(studioRoot, 'node_modules', 'vite', 'bin', 'vite.js')
const distRoot = path.join(studioRoot, 'dist')

/**
 * `emptyOutDir: false` keeps the phone online during a rebuild, but it also
 * means every rebuild leaves its previous hashed chunks behind. Measured on this
 * repo: 2397 js/css assets in dist/assets, of which only 504 were reachable from
 * the entry HTML - 1893 orphans holding 131 MB.
 *
 * Correctness rule: reachability from the entry HTML files, transitively. A
 * naive "is this filename mentioned anywhere in dist" scan is wrong, because
 * orphaned chunks import each other and so keep each other alive forever. That
 * bug was measured: it protected 2395 of 2397 files and reclaimed 1.
 *
 * Scope is deliberately narrow, because a wrong guess here silently breaks the
 * Studio editor:
 *   - Only `.js` / `.css` under dist/assets are eligible. Vite emits these with
 *     a content hash and every one is reachable from a static import string.
 *   - `.d.ts`, `.txt`, `.code-snippets`, `.tmLanguage` and fonts are never
 *     touched. Monaco/TypeScript build those paths at runtime, so they look
 *     unreachable to a text scan while being required.
 *   - `.html` entries are never touched.
 *   - A file must also be older than STALE_MS, so a client holding a cached
 *     index.html keeps working across the swap.
 *   - If no entry HTML is found, skip pruning entirely.
 */
const STALE_MS = 15 * 60 * 1000
const PRUNABLE = /\.(?:js|css)$/
const ASSET_REF = /[\w.-]+\.(?:js|css)/g

function collectReachable() {
  const assetsDir = path.join(distRoot, 'assets')
  let present
  try {
    present = new Set(readdirSync(assetsDir))
  } catch {
    return null
  }

  const reachable = new Set()
  const queue = []
  try {
    for (const entry of readdirSync(distRoot, { withFileTypes: true })) {
      if (entry.isFile() && entry.name.endsWith('.html')) queue.push(path.join(distRoot, entry.name))
    }
  } catch {
    return null
  }
  if (queue.length === 0) return null

  while (queue.length > 0) {
    const current = queue.shift()
    let body = ''
    try {
      body = readFileSync(current, 'utf8')
    } catch {
      continue
    }
    for (const match of body.matchAll(ASSET_REF)) {
      const name = path.basename(match[0])
      if (!present.has(name) || reachable.has(name)) continue
      reachable.add(name)
      queue.push(path.join(assetsDir, name))
    }
  }
  return reachable
}

function pruneOrphans() {
  const reachable = collectReachable()
  if (!reachable) {
    console.log('[build-watch] prune skipped: no entry HTML found')
    return
  }
  if (reachable.size === 0) {
    console.log('[build-watch] prune skipped: entry scan found no assets')
    return
  }

  const assetsDir = path.join(distRoot, 'assets')
  const cutoff = Date.now() - STALE_MS
  let removed = 0
  let freed = 0
  let names
  try {
    names = readdirSync(assetsDir)
  } catch {
    return
  }
  for (const name of names) {
    if (!PRUNABLE.test(name)) continue
    if (reachable.has(name)) continue
    const full = path.join(assetsDir, name)
    let info
    try {
      info = statSync(full)
    } catch {
      continue
    }
    if (!info.isFile() || info.mtimeMs > cutoff) continue
    try {
      unlinkSync(full)
      removed += 1
      freed += info.size
    } catch {}
  }
  if (removed > 0) {
    console.log(`[build-watch] pruned ${removed} orphan chunk(s), freed ${(freed / 1048576).toFixed(1)} MB`)
  }
}

const child = spawn(process.execPath, [viteBin, 'build', '--watch'], {
  cwd: studioRoot,
  stdio: ['inherit', 'pipe', 'inherit'],
  env: {
    ...process.env,
    NODE_OPTIONS: [process.env.NODE_OPTIONS, '--max-old-space-size=8192'].filter(Boolean).join(' '),
    KAIT_BUILD_KEEP_OUT_DIR: 'true',
  },
})

// Prune after each successful rebuild, detected from vite's own completion line.
let buffered = ''
child.stdout.on('data', (chunk) => {
  process.stdout.write(chunk)
  buffered += chunk.toString()
  const lines = buffered.split('\n')
  buffered = lines.pop() ?? ''
  for (const line of lines) {
    if (line.includes('built in')) pruneOrphans()
  }
})

const forward = (signal) => () => child.kill(signal)
process.on('SIGINT', forward('SIGINT'))
process.on('SIGTERM', forward('SIGTERM'))
child.on('exit', (code, signal) => {
  process.exit(signal ? 0 : (code ?? 0))
})
