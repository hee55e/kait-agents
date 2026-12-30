import fs from 'fs'
import path from 'path'
import { fileURLToPath } from 'url'
import * as ts from 'typescript'

const CONTRACT_DIR = path.dirname(fileURLToPath(import.meta.url))

export const PROJECT_ROOT = path.resolve(CONTRACT_DIR, '../../../../')
export const SRC_ROOT = path.join(PROJECT_ROOT, 'src')
export const DEBUG_ROOT = path.join(SRC_ROOT, 'components', 'debug')

export interface FunctionSpan {
  filePath: string
  name: string
  startLine: number
  endLine: number
  lineCount: number
}

export function toPosixPath(filePath: string): string {
  return filePath.split(path.sep).join('/')
}

export function walkTsFiles(rootDir: string): string[] {
  const results: string[] = []

  function walk(currentDir: string): void {
    const entries = fs.readdirSync(currentDir, { withFileTypes: true })
    for (const entry of entries) {
      const fullPath = path.join(currentDir, entry.name)
      if (entry.isDirectory()) {
        walk(fullPath)
        continue
      }

      const isTsFile = fullPath.endsWith('.ts') || fullPath.endsWith('.tsx')
      const isTestFile = /\.test\.tsx?$/.test(fullPath)
      if (!isTsFile || isTestFile || fullPath.endsWith('.d.ts')) continue
      results.push(fullPath)
    }
  }

  walk(rootDir)
  return results
}

export function getFileLineCount(filePath: string): number {
  const source = fs.readFileSync(filePath, 'utf8')
  return source.split(/\r?\n/).length
}

export function readImportSpecifiers(filePath: string): string[] {
  const source = fs.readFileSync(filePath, 'utf8')
  const scriptKind = filePath.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS
  const sourceFile = ts.createSourceFile(filePath, source, ts.ScriptTarget.Latest, true, scriptKind)

  const imports: string[] = []
  sourceFile.forEachChild((node) => {
    if (!ts.isImportDeclaration(node)) return
    if (!ts.isStringLiteral(node.moduleSpecifier)) return
    imports.push(node.moduleSpecifier.text)
  })
  return imports
}

export function collectFunctionSpans(filePath: string): FunctionSpan[] {
  const source = fs.readFileSync(filePath, 'utf8')
  const scriptKind = filePath.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS
  const sourceFile = ts.createSourceFile(filePath, source, ts.ScriptTarget.Latest, true, scriptKind)
  const spans: FunctionSpan[] = []

  function visit(node: ts.Node): void {
    if (isFunctionLikeNode(node)) {
      spans.push(buildFunctionSpan(node, sourceFile, filePath))
    }
    ts.forEachChild(node, visit)
  }

  visit(sourceFile)
  return spans
}

function isFunctionLikeNode(node: ts.Node): node is ts.FunctionLikeDeclaration {
  return (
    ts.isFunctionDeclaration(node) ||
    ts.isMethodDeclaration(node) ||
    ts.isArrowFunction(node) ||
    ts.isFunctionExpression(node)
  )
}

function buildFunctionSpan(
  node: ts.FunctionLikeDeclaration,
  sourceFile: ts.SourceFile,
  filePath: string
): FunctionSpan {
  const start = sourceFile.getLineAndCharacterOfPosition(node.getStart(sourceFile)).line + 1
  const end = sourceFile.getLineAndCharacterOfPosition(node.getEnd()).line + 1
  return {
    filePath,
    name: resolveFunctionName(node, sourceFile),
    startLine: start,
    endLine: end,
    lineCount: end - start + 1,
  }
}

function resolveFunctionName(node: ts.FunctionLikeDeclaration, sourceFile: ts.SourceFile): string {
  if (ts.isFunctionDeclaration(node) && node.name) return node.name.text
  if (ts.isMethodDeclaration(node)) return node.name.getText(sourceFile)
  if (ts.isFunctionExpression(node) && node.name) return node.name.text

  const parent = node.parent
  if (parent && ts.isVariableDeclaration(parent) && ts.isIdentifier(parent.name)) {
    return parent.name.text
  }
  return '<anonymous>'
}
