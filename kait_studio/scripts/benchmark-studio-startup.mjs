import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { chromium } from 'playwright'

function positiveInt(value, fallback) {
  const parsed = Number.parseInt(String(value ?? ''), 10)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback
}

function percentile(values, ratio) {
  if (values.length === 0) return null
  const sorted = [...values].sort((left, right) => left - right)
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil(sorted.length * ratio) - 1))
  return sorted[index] ?? null
}

function summarize(values) {
  const finite = values.filter((value) => typeof value === 'number' && Number.isFinite(value))
  return {
    count: finite.length,
    p50Ms: percentile(finite, 0.5),
    p95Ms: percentile(finite, 0.95),
    minMs: finite.length > 0 ? Math.min(...finite) : null,
    maxMs: finite.length > 0 ? Math.max(...finite) : null,
  }
}


function findMarkElapsedMs(run, label) {
  return run.snapshot?.marks?.find((mark) => mark.label === label)?.elapsedMs
}

function summarizeMarkDelta(runs, startLabel, endLabel) {
  return summarize(runs.map((run) => {
    const startMs = findMarkElapsedMs(run, startLabel)
    const endMs = findMarkElapsedMs(run, endLabel)
    return Number.isFinite(startMs) && Number.isFinite(endMs)
      ? Math.round((endMs - startMs) * 10) / 10
      : null
  }))
}

const runs = positiveInt(process.env.KAIT_STUDIO_BENCHMARK_RUNS, 10)
const warmups = positiveInt(process.env.KAIT_STUDIO_BENCHMARK_WARMUPS, 2)
const timeoutMs = positiveInt(process.env.KAIT_STUDIO_BENCHMARK_TIMEOUT_MS, 60_000)
const baseUrl = process.env.KAIT_STUDIO_BENCHMARK_URL || 'http://127.0.0.1:3001/'
const storageStatePath = process.env.KAIT_STUDIO_BENCHMARK_STORAGE_STATE
const storageMode = process.env.KAIT_STUDIO_BENCHMARK_STORAGE_MODE === 'cold' ? 'cold' : 'carry'
const outputPath = process.env.KAIT_STUDIO_BENCHMARK_OUTPUT

const reactScanOverride = process.env.KAIT_STUDIO_BENCHMARK_REACT_SCAN

const launchOptions = { headless: true }
if (process.env.KAIT_STUDIO_BENCHMARK_EXECUTABLE_PATH) {
  launchOptions.executablePath = process.env.KAIT_STUDIO_BENCHMARK_EXECUTABLE_PATH
}

const browser = await chromium.launch(launchOptions)
const measuredRuns = []
let carriedStorageState = storageStatePath

try {
  for (let index = 0; index < warmups + runs; index += 1) {
    const context = await browser.newContext({
      viewport: { width: 1280, height: 900 },
      ...(carriedStorageState ? { storageState: carriedStorageState } : {}),
    })
    const page = await context.newPage()
    const url = new URL(baseUrl)

    if (!url.searchParams.has('reactScan') && !url.searchParams.has('scan')) {
      url.searchParams.set('reactScan', reactScanOverride === '1' ? '1' : '0')
    }
    url.searchParams.set('startup_timing', '1')
    url.searchParams.set('benchmark_run', String(index + 1))

    const toolStart = performance.now()
    await page.goto(url.toString(), { waitUntil: 'commit', timeout: timeoutMs })
    await page.waitForFunction(
      () => window.__KAIT_STARTUP_PERFORMANCE__?.status === 'ready',
      null,
      { timeout: timeoutMs },
    )
    const browserToolWallMs = Math.round((performance.now() - toolStart) * 10) / 10
    const snapshot = await page.evaluate(() => window.__KAIT_STARTUP_PERFORMANCE__)
    const record = { index: index + 1, browserToolWallMs, snapshot }
    if (index >= warmups) measuredRuns.push(record)
    if (storageMode === 'carry') {
      carriedStorageState = await context.storageState()
    }
    await context.close()
  }
} finally {
  await browser.close()
}

const report = {
  schemaVersion: 1,
  baseUrl,
  warmups,
  runs,
  capturedAt: new Date().toISOString(),

  benchmarkConfig: {
    reactScan: new URL(baseUrl).searchParams.get('reactScan')
      ?? new URL(baseUrl).searchParams.get('scan')
      ?? (reactScanOverride === '1' ? '1' : '0'),
    viewport: { width: 1280, height: 900 },
    storageMode,
    storageStateSource: storageStatePath ? 'provided' : 'empty',
  },
  summary: {
    browserToolWall: summarize(measuredRuns.map((run) => run.browserToolWallMs)),
    interactionReady: summarize(measuredRuns.map((run) => run.snapshot?.elapsedMs)),

    defaultShellToAppShellModule: summarizeMarkDelta(
      measuredRuns,
      'renderer:studio-mode-router:route:default-shell',
      'renderer:app-shell:module-loaded',
    ),
    appShellModuleToPresented: summarizeMarkDelta(
      measuredRuns,
      'renderer:app-shell:module-loaded',
      'renderer:app-shell:presented',
    ),
    processors: summarize(measuredRuns.map((run) => run.snapshot?.resources?.find((resource) => resource.key === 'sidebar.processors')?.durationMs)),
    sidebarCriticalData: summarize(measuredRuns.map((run) => run.snapshot?.resources?.find((resource) => resource.key === 'sidebar.critical_data')?.durationMs)),
    frameGapP95: summarize(measuredRuns.map((run) => run.snapshot?.frames?.p95Ms)),
    frameGapMax: summarize(measuredRuns.map((run) => run.snapshot?.frames?.maxMs)),
    longTaskTotal: summarize(measuredRuns.map((run) => run.snapshot?.longTasks?.totalMs)),
  },
  measuredRuns,
}

const serialized = `${JSON.stringify(report, null, 2)}\n`
if (outputPath) {
  fs.mkdirSync(path.dirname(outputPath), { recursive: true })
  fs.writeFileSync(outputPath, serialized, 'utf8')
}
process.stdout.write(serialized)
