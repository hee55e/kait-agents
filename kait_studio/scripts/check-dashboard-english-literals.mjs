#!/usr/bin/env node

// Guards dashboard surfaces against hardcoded ENGLISH user-visible literals.
//
// `check-no-hangul-literals.mjs` only flags Hangul, so an all-English card such as
// DesktopPerformanceCard passed every gate while rendering untranslated text inside the
// Korean dashboard. This checker closes that hole for the scoped dashboard surfaces.
//
// Two detection tiers keep precision high:
//   - ui-text: JSX children and text-bearing JSX attributes. Anything with a letter is
//     user-visible there, so even single words ("Snapshot", "Window") are violations.
//   - prose: any other string literal that reads like an English sentence fragment
//     (3+ plain English words). Catches setError('...') / alert titles without flagging
//     identifiers, Tailwind classes, API paths or recharts dataKeys.

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)
const srcRoot = path.resolve(__dirname, '../src')
const baselinePath = path.resolve(__dirname, 'dashboard-english-literals-baseline.txt')

// Scoped surfaces. Extend deliberately: every added path must be clean or baselined.
const SCOPE = [
  'components/dashboard',
  'workspaces/DashboardWorkspace.tsx',
]

const testFilePattern = /\.(test|spec)\.[tj]sx?$/i
const sourceExtensions = new Set(['.ts', '.tsx'])

// JSX attributes whose value is rendered to (or read aloud to) the user.
const TEXT_ATTRIBUTES = new Set([
  'alt',
  'aria-description',
  'aria-label',
  'aria-placeholder',
  'aria-roledescription',
  'aria-valuetext',
  'label',
  'placeholder',
  'title',
])

// Translation accessors: their first argument is a key, not display text.
const TRANSLATION_CALLEES = new Set(['t', 'translate'])

function collectFiles(target, out = []) {
  const stat = fs.statSync(target)
  if (stat.isFile()) {
    if (sourceExtensions.has(path.extname(target)) && !testFilePattern.test(path.basename(target))) {
      out.push(target)
    }
    return out
  }
  for (const entry of fs.readdirSync(target, { withFileTypes: true })) {
    collectFiles(path.join(target, entry.name), out)
  }
  return out
}

function hasLetters(text) {
  return /[A-Za-z]/.test(text)
}

// Units, counts, separators, env/constant tokens and API routes are not translatable copy.
function isNonTranslatableToken(text) {
  const trimmed = text.trim()
  if (!trimmed || !hasLetters(trimmed)) return true
  if (/^[\d.,\s]*(?:[KMGT]?i?B|ms|s|%|px|rem)$/.test(trimmed)) return true
  if (/^[A-Z][A-Z0-9_]*(?:=\S*)?$/.test(trimmed)) return true
  if (/^(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+\/\S*$/.test(trimmed)) return true
  return false
}

function isEnglishWord(token) {
  return /^[A-Za-z][A-Za-z'’]*[.,!?:;)]?$/.test(token)
}

// English sentence fragment: 3+ plain words, majority of tokens being words.
function looksLikeEnglishProse(text) {
  const trimmed = text.trim()
  if (trimmed.length < 8 || !hasLetters(trimmed)) return false
  if (/^https?:\/\//i.test(trimmed)) return false
  if (/^[./~]/.test(trimmed)) return false
  const tokens = trimmed.split(/\s+/)
  if (tokens.length < 3) return false
  const words = tokens.filter(isEnglishWord)
  return words.length >= 3 && words.length / tokens.length >= 0.6
}

function relative(filePath) {
  return path.relative(process.cwd(), filePath).replaceAll(path.sep, '/')
}

function isTranslationKeyArgument(node) {
  const parent = node.parent
  if (!parent || !ts.isCallExpression(parent) || parent.arguments[0] !== node) return false
  const callee = parent.expression
  if (ts.isIdentifier(callee)) return TRANSLATION_CALLEES.has(callee.text)
  if (ts.isPropertyAccessExpression(callee)) return TRANSLATION_CALLEES.has(callee.name.text)
  return false
}

// Returns the JSX attribute name when the node is that attribute's value.
function enclosingJsxAttributeName(node) {
  let current = node.parent
  if (current && ts.isJsxExpression(current)) current = current.parent
  if (current && ts.isJsxAttribute(current)) {
    return ts.isIdentifier(current.name) ? current.name.text : current.name.getText()
  }
  return null
}

// True when the literal is rendered by a JSX child expression, e.g.
// `{ready ? 'Captured' : 'None'}` or `{label ?? 'Unknown'}`. Only value positions count:
// a comparison operand or a call argument reaching the same expression is not display text.
function isRenderedJsxChildExpression(node) {
  let current = node
  let parent = current.parent

  while (parent) {
    if (ts.isJsxExpression(parent)) {
      // A JSX attribute value is handled by the attribute check, not here.
      return !!parent.parent && (ts.isJsxElement(parent.parent) || ts.isJsxFragment(parent.parent))
    }

    if (ts.isParenthesizedExpression(parent)) {
      // pass through
    } else if (ts.isConditionalExpression(parent)) {
      if (parent.whenTrue !== current && parent.whenFalse !== current) return false
    } else if (ts.isBinaryExpression(parent)) {
      const operator = parent.operatorToken.kind
      const isFallback =
        operator === ts.SyntaxKind.QuestionQuestionToken ||
        operator === ts.SyntaxKind.BarBarToken ||
        operator === ts.SyntaxKind.AmpersandAmpersandToken
      if (!isFallback) return false
    } else {
      return false
    }

    current = parent
    parent = current.parent
  }

  return false
}

function isModuleSpecifier(node) {
  const parent = node.parent
  if (!parent) return false
  return (
    (ts.isImportDeclaration(parent) && parent.moduleSpecifier === node) ||
    (ts.isExportDeclaration?.(parent) && parent.moduleSpecifier === node) ||
    (ts.isCallExpression(parent) && parent.expression.kind === ts.SyntaxKind.ImportKeyword)
  )
}

const violations = []

for (const scopeEntry of SCOPE) {
  const scopePath = path.join(srcRoot, scopeEntry)
  if (!fs.existsSync(scopePath)) {
    console.error(`[dashboard-i18n] scope path missing: src/${scopeEntry}`)
    process.exit(1)
  }

  for (const filePath of collectFiles(scopePath)) {
    const source = fs.readFileSync(filePath, 'utf8')
    const sourceFile = ts.createSourceFile(
      filePath,
      source,
      ts.ScriptTarget.Latest,
      true,
      filePath.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS
    )

    const report = (node, text, tier) => {
      const line = sourceFile.getLineAndCharacterOfPosition(node.getStart(sourceFile)).line + 1
      const snippet = text.replace(/\s+/g, ' ').trim().slice(0, 120)
      violations.push(`${relative(filePath)}:${line}: [${tier}] ${snippet}`)
    }

    const staticTemplateText = (node) =>
      [node.head.text, ...node.templateSpans.map((span) => span.literal.text)].join(' ')

    const inspectLiteral = (node, text) => {
      if (isModuleSpecifier(node) || isTranslationKeyArgument(node)) return

      const attributeName = enclosingJsxAttributeName(node)
      if (attributeName !== null) {
        if (!TEXT_ATTRIBUTES.has(attributeName)) return
        if (isNonTranslatableToken(text)) return
        report(node, text, 'ui-text')
        return
      }

      if (isRenderedJsxChildExpression(node)) {
        if (!isNonTranslatableToken(text)) report(node, text, 'ui-text')
        return
      }

      if (looksLikeEnglishProse(text)) report(node, text, 'prose')
    }

    const visit = (node) => {
      if (ts.isJsxText(node)) {
        const text = node.getText(sourceFile)
        if (!isNonTranslatableToken(text)) report(node, text, 'ui-text')
      } else if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
        inspectLiteral(node, node.text)
      } else if (ts.isTemplateExpression(node)) {
        inspectLiteral(node, staticTemplateText(node))
      }
      ts.forEachChild(node, visit)
    }

    visit(sourceFile)
  }
}

function loadBaseline() {
  if (!fs.existsSync(baselinePath)) return null
  return new Set(
    fs
      .readFileSync(baselinePath, 'utf8')
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter((line) => line.length > 0 && !line.startsWith('#'))
  )
}

// Line numbers drift with unrelated edits; match on file + tier + text.
// Snippets are sliced at 120 chars, so a cut mid-word leaves a trailing space that the
// baseline file (trimmed per line) does not keep; collapse and trim both sides.
function normalizeEntry(entry) {
  return entry.replace(/^(.+?):\d+: \[(.+?)\] /, '$1: [$2] ').replace(/\s+/g, ' ').trim()
}

const updateBaseline = process.argv.includes('--update-baseline')
const baseline = loadBaseline()
const scopeLabel = SCOPE.map((entry) => `src/${entry}`).join(', ')

// Without an update path the baseline can only be written by hand, so it ages in
// place: entries for already-translated files stay while new violations pile up and
// the gate reports every one of them as a regression. Regenerating is a deliberate
// act, like the sibling check-no-hangul-literals.mjs.
if (updateBaseline) {
  const header = [
    '# Hardcoded English UI literal baseline for dashboard surfaces.',
    '#',
    '# check-dashboard-english-literals.mjs blocks NEW English user-visible literals; these are',
    '# the pre-existing ones. Line numbers are informational — entries match on file + tier +',
    '# text, so unrelated edits above them do not reopen a baselined violation.',
    '#',
    '# Regenerate after fixing violations:',
    '#   node scripts/check-dashboard-english-literals.mjs --update-baseline',
    '# Reducing this list means routing those messages through useTranslation() at the render',
    '# site, then regenerating so the entry drops out.',
  ]
  const body = violations.map((violation) => violation.replace(/\s+/g, ' ').trim())
  fs.writeFileSync(baselinePath, [...header, ...body].join('\n') + '\n', 'utf8')
  console.log(
    `[dashboard-i18n] baseline rewritten: ${body.length} entries -> ${relative(baselinePath)}`
  )
  process.exit(0)
}

if (violations.length === 0) {
  console.log(`[dashboard-i18n] no hardcoded English UI literals (${scopeLabel})`)
  process.exit(0)
}

if (!baseline) {
  console.error(`[dashboard-i18n] hardcoded English UI literals found (${scopeLabel}):`)
  for (const violation of violations.slice(0, 200)) console.error(`- ${violation}`)
  if (violations.length > 200) console.error(`... and ${violations.length - 200} more`)
  console.error('\nRoute user-visible text through useTranslation() and add keys to src/locales/{ko,en}.json.')
  process.exit(1)
}

const normalizedBaseline = new Set(Array.from(baseline, normalizeEntry))
const unexpected = violations.filter((violation) => !normalizedBaseline.has(normalizeEntry(violation)))

if (unexpected.length > 0) {
  console.error('[dashboard-i18n] NEW hardcoded English UI literals found:')
  for (const violation of unexpected.slice(0, 200)) console.error(`- ${violation}`)
  if (unexpected.length > 200) console.error(`... and ${unexpected.length - 200} more`)
  console.error('\nRoute user-visible text through useTranslation() and add keys to src/locales/{ko,en}.json.')
  process.exit(1)
}

const normalizedViolations = new Set(violations.map(normalizeEntry))
const resolved = Array.from(baseline).filter((entry) => !normalizedViolations.has(normalizeEntry(entry)))
if (resolved.length > 0) {
  console.warn(
    `[dashboard-i18n] ${resolved.length} baseline entries are now resolved. ` +
      `Consider updating ${relative(baselinePath)}`
  )
}

console.log(
  `[dashboard-i18n] no NEW hardcoded English UI literals ` +
    `(baseline=${baseline.size}, observed=${violations.length})`
)
