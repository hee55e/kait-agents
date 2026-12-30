import fs from 'fs'
import path from 'path'
import ts from 'typescript'

const root = path.resolve('src')
const excludedDirs = [path.join(root, 'locales')]
const baselinePath = path.resolve('scripts/hardcoded-literals-baseline.txt')

// Without an update path the baseline can only ever be written by hand, so it
// ages in place: the file was last touched in July while the source kept
// growing, and the gate then reports every new literal as a regression at once.
// Regenerating is a deliberate act, like the other ratchet gates' --update-baseline.
const updateBaseline = process.argv.includes('--update-baseline')

function normalizeBaselineEntry(entry) {
  return entry.replace(/^(.+?):\d+: \[(.+?)\] /, '$1: [$2] ')
}

function collectFiles(dir, out = []) {
  const entries = fs.readdirSync(dir, { withFileTypes: true })
  for (const entry of entries) {
    const fullPath = path.join(dir, entry.name)
    if (excludedDirs.some((d) => fullPath.startsWith(d))) continue
    if (entry.isDirectory()) {
      collectFiles(fullPath, out)
      continue
    }
    if (!/\.(ts|tsx)$/.test(entry.name)) continue
    if (/\.(test|spec)\.(ts|tsx)$/.test(entry.name)) continue
    out.push(fullPath)
  }
  return out
}

function hasHangul(text) {
  return /[가-힣]/.test(text)
}

const ROMANIZED_TOKEN_PATTERNS = [
  /\bhaetseupnida\b/i,
  /\bitseupnida\b/i,
  /\beopseum\b/i,
  /\bdeungrok\b/i,
  /\bseolmyeong\b/i,
  /\bmyeongryeong\b/i,
  /\bpaeteon\b/i,
  /\bgeurup\b/i,
  /\bpokeoseu\b/i,
  /\btempeulrit\b/i,
  /\bseupek\b/i,
  /\bgwangye\b/i,
  /\bsingyeong\b/i,
  /\bhwangyeongbyeonsu\b/i,
  /\bparamiteo\b/i,
  /\bbyeonsumyeong\b/i,
  /\bgyejeong\b/i,
  /\bopsidieon\b/i,
  /\briseuteu\b/i,
  /\bchukso\b/i,
  /\bhwakdae\b/i,
  /\bkeulrik\b/i,
  /\bjaeembedding\b/i,
]

function findRomanizedToken(text) {
  for (const pattern of ROMANIZED_TOKEN_PATTERNS) {
    const match = text.match(pattern)
    if (match?.[0]) return match[0]
  }
  return null
}

function getLine(sourceFile, pos) {
  return sourceFile.getLineAndCharacterOfPosition(pos).line + 1
}

function rel(filePath) {
  return path.relative(process.cwd(), filePath).replace(/\\/g, '/')
}

const violations = []

for (const filePath of collectFiles(root)) {
  const source = fs.readFileSync(filePath, 'utf8')
  const sourceFile = ts.createSourceFile(
    filePath,
    source,
    ts.ScriptTarget.Latest,
    true,
    filePath.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS
  )

  const report = (node, text) => {
    const hangul = hasHangul(text)
    const romanizedToken = findRomanizedToken(text)
    if (!hangul && !romanizedToken) return
    const line = getLine(sourceFile, node.getStart(sourceFile))
    const snippet = text.replace(/\s+/g, ' ').trim().slice(0, 120)
    const reason = hangul ? 'hangul' : `romanized:${romanizedToken}`
    violations.push(`${rel(filePath)}:${line}: [${reason}] ${snippet}`)
  }

  const visit = (node) => {
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
      report(node, node.text)
    } else if (ts.isTemplateExpression(node)) {
      const staticText = [
        node.head.text,
        ...node.templateSpans.map((span) => span.literal.text),
      ].join('')
      report(node, staticText)
    } else if (ts.isJsxText(node)) {
      report(node, node.getText(sourceFile))
    }
    ts.forEachChild(node, visit)
  }

  visit(sourceFile)
}

const loadBaseline = () => {
  if (!fs.existsSync(baselinePath)) return null
  const lines = fs
    .readFileSync(baselinePath, 'utf8')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0 && !line.startsWith('#'))
  return new Set(lines)
}

const baseline = loadBaseline()

if (updateBaseline) {
  const header = [
    '# hardcoded Hangul/romanized baseline',
    '# 신규 위반만 차단하고 기존 부채는 Language Contract 기준으로 점진 감축',
  ]
  const body = violations.map((violation) => violation.replace(/\s+/g, ' ').trim())
  fs.writeFileSync(baselinePath, [...header, ...body].join('\n') + '\n', 'utf8')
  console.log(
    `[hardcoded-check] baseline rewritten: ${body.length} entries -> ${path.relative(process.cwd(), baselinePath)}`
  )
  process.exit(0)
}
if (violations.length > 0) {
  if (baseline) {
    const normalizedBaseline = new Set(Array.from(baseline, normalizeBaselineEntry))
    const unexpected = violations.filter((violation) => !normalizedBaseline.has(normalizeBaselineEntry(violation)))
    if (unexpected.length > 0) {
      console.error('[hardcoded-check] NEW Hangul/romanized literals found in runtime code:')
      for (const violation of unexpected.slice(0, 200)) {
        console.error(`- ${violation}`)
      }
      if (unexpected.length > 200) {
        console.error(`... and ${unexpected.length - 200} more`)
      }
      process.exit(1)
    }

    const normalizedViolations = new Set(violations.map(normalizeBaselineEntry))
    const resolved = Array.from(baseline).filter((entry) => !normalizedViolations.has(normalizeBaselineEntry(entry)))
    if (resolved.length > 0) {
      console.warn(
        `[hardcoded-check] ${resolved.length} baseline entries are now resolved. ` +
          `Consider updating ${path.relative(process.cwd(), baselinePath)}`
      )
    }

    console.log(
      `[hardcoded-check] no NEW Hangul/suspicious-romanized literals ` +
        `(baseline=${baseline.size}, observed=${violations.length})`
    )
    process.exit(0)
  }

  console.error('[hardcoded-check] Hangul or suspicious romanized literals found in runtime code:')
  for (const violation of violations.slice(0, 200)) {
    console.error(`- ${violation}`)
  }
  if (violations.length > 200) {
    console.error(`... and ${violations.length - 200} more`)
  }
  process.exit(1)
}

console.log('[hardcoded-check] no Hangul/suspicious-romanized literals in runtime code')
