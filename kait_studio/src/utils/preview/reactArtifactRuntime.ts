import { normalizeCodeForPreview, orderDefinedComponentNames } from './codeClean'

export type ReactArtifactRuntimeKind = 'simple-preview' | 'invalid-code' | 'sandpack-app'

export interface ReactArtifactDiagnostic {
  line: number | null
  column: number | null
  message: string
  source: 'typescript' | 'artifact'
}

export interface SandpackArtifactConfig {
  files: Record<string, string>
  dependencies: Record<string, string>
  activeFile: string
  entry: string
  environment: 'create-react-app'
}

export interface ReactArtifactRuntimeAnalysis {
  kind: ReactArtifactRuntimeKind
  normalizedSource: string
  cleanedCode: string
  componentNames: string[]
  hasExplicitMount: boolean
  runtimeCode: string | null
  diagnostics: ReactArtifactDiagnostic[]
  sandpack: SandpackArtifactConfig | null
}

interface ArtifactSourceMeta {
  importSpecifiers: string[]
  definedComponentNames: string[]
  hasExplicitMount: boolean
}

interface ParsedArtifactSource {
  sourceText: string
  sourceFile: import('typescript').SourceFile
  parseDiagnostics: import('typescript').Diagnostic[]
}

function isRelativeImport(specifier: string): boolean {
  return (
    specifier.startsWith('./') ||
    specifier.startsWith('../') ||
    specifier.startsWith('/') ||
    specifier.startsWith('@/') ||
    specifier.startsWith('~/')
  )
}

function packageNameFromSpecifier(specifier: string): string {
  if (specifier.startsWith('@')) {
    const [scope, name] = specifier.split('/')
    return scope && name ? `${scope}/${name}` : specifier
  }

  const [name] = specifier.split('/')
  return name || specifier
}

const SIMPLE_PREVIEW_SUPPORTED_IMPORTS = new Set([
  'react',
  'react-dom',
  'react-dom/client',
  'framer-motion',
  'motion',
  'motion/react',
  'motion/react-client',
  'lucide-react',
  'recharts',
  'three',
  'zustand',
])

function isSimplePreviewSupportedImport(specifier: string): boolean {
  return SIMPLE_PREVIEW_SUPPORTED_IMPORTS.has(specifier)
}

function isPascalCaseName(name: string): boolean {
  return /^[A-Z][a-zA-Z0-9]*$/.test(name)
}

function parseArtifactSource(
  tsModule: typeof import('typescript'),
  sourceText: string
): ParsedArtifactSource {
  const sourceFile = tsModule.createSourceFile(
    'artifact.tsx',
    sourceText,
    tsModule.ScriptTarget.ES2022,
    true,
    tsModule.ScriptKind.TSX
  )

  return {
    sourceText,
    sourceFile,
    parseDiagnostics:
      (sourceFile as import('typescript').SourceFile & {
        parseDiagnostics?: import('typescript').Diagnostic[]
      }).parseDiagnostics || [],
  }
}

function selectArtifactSourceForRuntime(
  tsModule: typeof import('typescript'),
  rawSource: string
): ParsedArtifactSource {
  const parsedRawSource = parseArtifactSource(tsModule, rawSource)
  if (parsedRawSource.parseDiagnostics.length === 0) {
    return parsedRawSource
  }

  const normalizedSource = normalizeCodeForPreview(rawSource)
  if (normalizedSource === rawSource) {
    return parsedRawSource
  }

  const parsedNormalizedSource = parseArtifactSource(tsModule, normalizedSource)
  if (parsedNormalizedSource.parseDiagnostics.length < parsedRawSource.parseDiagnostics.length) {
    return parsedNormalizedSource
  }

  return parsedRawSource
}

function isExplicitMountCall(
  tsModule: typeof import('typescript'),
  node: import('typescript').CallExpression
): boolean {
  if (tsModule.isIdentifier(node.expression)) {
    return node.expression.text === 'createRoot'
  }

  if (!tsModule.isPropertyAccessExpression(node.expression)) {
    return false
  }

  const { expression, name } = node.expression
  if (!tsModule.isIdentifier(name)) {
    return false
  }

  if (name.text === 'createRoot') {
    return tsModule.isIdentifier(expression) && expression.text === 'ReactDOM'
  }

  if (name.text === 'render') {
    return tsModule.isIdentifier(expression) && (expression.text === 'ReactDOM' || expression.text === 'root')
  }

  return false
}

function collectArtifactSourceMeta(
  tsModule: typeof import('typescript'),
  sourceFile: import('typescript').SourceFile
): ArtifactSourceMeta {
  const matches: Array<{ index: number; name: string }> = []
  const seenNames = new Set<string>()
  const importSpecifiers: string[] = []
  let hasExplicitMount = false

  const pushName = (name: string | undefined, index: number) => {
    if (!name || !isPascalCaseName(name) || seenNames.has(name)) {
      return
    }

    seenNames.add(name)
    matches.push({ index, name })
  }

  const visit = (node: import('typescript').Node) => {
    if (tsModule.isImportDeclaration(node) && tsModule.isStringLiteral(node.moduleSpecifier)) {
      importSpecifiers.push(node.moduleSpecifier.text)
    }

    if (tsModule.isFunctionDeclaration(node) && node.name) {
      pushName(node.name.text, node.name.getStart(sourceFile))
    } else if (tsModule.isClassDeclaration(node) && node.name) {
      pushName(node.name.text, node.name.getStart(sourceFile))
    } else if (tsModule.isVariableDeclaration(node) && tsModule.isIdentifier(node.name)) {
      pushName(node.name.text, node.name.getStart(sourceFile))
    } else if (!hasExplicitMount && tsModule.isCallExpression(node) && isExplicitMountCall(tsModule, node)) {
      hasExplicitMount = true
    }

    tsModule.forEachChild(node, visit)
  }

  visit(sourceFile)
  matches.sort((left, right) => left.index - right.index)

  return {
    importSpecifiers,
    definedComponentNames: matches.map((match) => match.name),
    hasExplicitMount,
  }
}

function stripStatementModifiers(
  tsModule: typeof import('typescript'),
  modifiers?: import('typescript').NodeArray<import('typescript').ModifierLike>
): import('typescript').NodeArray<import('typescript').ModifierLike> | undefined {
  if (!modifiers || modifiers.length === 0) {
    return undefined
  }

  const filtered = modifiers.filter((modifier) => (
    modifier.kind !== tsModule.SyntaxKind.ExportKeyword &&
    modifier.kind !== tsModule.SyntaxKind.DefaultKeyword &&
    modifier.kind !== tsModule.SyntaxKind.DeclareKeyword
  ))

  return filtered.length > 0 ? tsModule.factory.createNodeArray(filtered) : undefined
}

function createSimplePreviewCleanupTransformer(
  tsModule: typeof import('typescript')
): import('typescript').TransformerFactory<import('typescript').SourceFile> {
  return (context) => {
    const visit: import('typescript').Visitor = (node) => {
      if (
        tsModule.isImportDeclaration(node) ||
        tsModule.isImportEqualsDeclaration(node) ||
        tsModule.isExportDeclaration(node) ||
        tsModule.isExportAssignment(node)
      ) {
        return undefined
      }

      if (tsModule.isVariableStatement(node)) {
        return tsModule.factory.updateVariableStatement(
          node,
          stripStatementModifiers(tsModule, node.modifiers),
          node.declarationList
        )
      }

      if (tsModule.isFunctionDeclaration(node)) {
        return tsModule.factory.updateFunctionDeclaration(
          node,
          stripStatementModifiers(tsModule, node.modifiers),
          node.asteriskToken,
          node.name,
          node.typeParameters,
          node.parameters,
          node.type,
          node.body
        )
      }

      if (tsModule.isClassDeclaration(node)) {
        return tsModule.factory.updateClassDeclaration(
          node,
          stripStatementModifiers(tsModule, node.modifiers),
          node.name,
          node.typeParameters,
          node.heritageClauses,
          node.members
        )
      }

      if (tsModule.isEnumDeclaration(node)) {
        return tsModule.factory.updateEnumDeclaration(
          node,
          stripStatementModifiers(tsModule, node.modifiers),
          node.name,
          node.members
        )
      }

      return tsModule.visitEachChild(node, visit, context)
    }

    return (node) => tsModule.visitNode(node, visit) as import('typescript').SourceFile
  }
}

function buildSimplePreviewSource(
  tsModule: typeof import('typescript'),
  sourceFile: import('typescript').SourceFile
): string {
  const transformed = tsModule.transform(sourceFile, [createSimplePreviewCleanupTransformer(tsModule)])

  try {
    const printer = tsModule.createPrinter({ newLine: tsModule.NewLineKind.LineFeed })
    return printer.printFile(transformed.transformed[0] as import('typescript').SourceFile)
  } finally {
    transformed.dispose()
  }
}

function formatDiagnostic(
  tsModule: typeof import('typescript'),
  diagnostic: import('typescript').Diagnostic,
  sourceFile?: import('typescript').SourceFile
): ReactArtifactDiagnostic {
  const message = tsModule.flattenDiagnosticMessageText(diagnostic.messageText, '\n')

  if (!sourceFile || diagnostic.start == null) {
    return {
      line: null,
      column: null,
      message,
      source: 'typescript',
    }
  }

  const { line, character } = sourceFile.getLineAndCharacterOfPosition(diagnostic.start)
  return {
    line: line + 1,
    column: character + 1,
    message,
    source: 'typescript',
  }
}

function dedupeDiagnostics(diagnostics: ReactArtifactDiagnostic[]): ReactArtifactDiagnostic[] {
  const seen = new Set<string>()
  return diagnostics.filter((diagnostic) => {
    const key = `${diagnostic.source}:${diagnostic.line ?? ''}:${diagnostic.column ?? ''}:${diagnostic.message}`
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

function buildSandpackBootstrapImports(): string {
  return [
    "import { createElement as __KAIT_CREATE_ELEMENT__ } from 'react'",
    "import { createRoot as __KAIT_CREATE_ROOT__ } from 'react-dom/client'",
  ].join('\n')
}

function buildBootstrapCode(componentNames: string[]): string {
  const componentChecks = componentNames
    .map((name) => `typeof ${name} !== 'undefined' ? ${name} :`)
    .join('\n  ')

  return `
const __KAIT_COMPONENT__ =
  ${componentChecks}
  null;

if (!__KAIT_COMPONENT__) {
  throw new Error('No React component found to render.');
}

const __kaitContainer = document.getElementById('root');
if (!__kaitContainer) {
  throw new Error('Missing #root element for React artifact.');
}

const __kaitRoot = __KAIT_CREATE_ROOT__(__kaitContainer);
__kaitRoot.render(__KAIT_CREATE_ELEMENT__(__KAIT_COMPONENT__));
`.trim()
}

function buildSandpackSource(
  normalizedSource: string,
  componentNames: string[],
  hasExplicitMount: boolean
): string {
  if (hasExplicitMount) {
    return normalizedSource
  }

  return `${buildSandpackBootstrapImports()}\n\n${normalizedSource.trim()}\n\n${buildBootstrapCode(componentNames)}\n`
}

export async function analyzeReactArtifactRuntime(content: string): Promise<ReactArtifactRuntimeAnalysis> {
  const tsModule = await import('typescript')
  const {
    sourceText: normalizedSource,
    sourceFile,
    parseDiagnostics,
  } = selectArtifactSourceForRuntime(tsModule, content)
  const cleanedCode = buildSimplePreviewSource(tsModule, sourceFile)
  const {
    importSpecifiers,
    definedComponentNames,
    hasExplicitMount,
  } = collectArtifactSourceMeta(tsModule, sourceFile)
  const componentNames = orderDefinedComponentNames(definedComponentNames)

  const diagnostics: ReactArtifactDiagnostic[] = []

  parseDiagnostics.forEach((diagnostic) => {
    diagnostics.push(formatDiagnostic(tsModule, diagnostic, sourceFile))
  })

  const relativeImports = importSpecifiers.filter(isRelativeImport)
  relativeImports.forEach((specifier) => {
    diagnostics.push({
      line: null,
      column: null,
      message: `Local import '${specifier}' is not available in a single-file artifact.`,
      source: 'artifact',
    })
  })

  const transpileResult = tsModule.transpileModule(cleanedCode, {
    compilerOptions: {
      jsx: tsModule.JsxEmit.React,
      target: tsModule.ScriptTarget.ES2020,
      module: tsModule.ModuleKind.None,
    },
    fileName: 'artifact.tsx',
    reportDiagnostics: true,
  })

  ;(transpileResult.diagnostics || []).forEach((diagnostic) => {
    if (diagnostic.category !== tsModule.DiagnosticCategory.Error) return
    diagnostics.push(formatDiagnostic(tsModule, diagnostic))
  })

  const normalizedDiagnostics = dedupeDiagnostics(diagnostics)

  if (!hasExplicitMount && definedComponentNames.length === 0) {
    normalizedDiagnostics.push({
      line: null,
      column: null,
      message: 'No React component export or mount target was found in this artifact.',
      source: 'artifact',
    })
  }

  const dedupedDiagnostics = dedupeDiagnostics(normalizedDiagnostics)
  const hasErrors = dedupedDiagnostics.length > 0

  if (hasErrors) {
    return {
      kind: 'invalid-code',
      normalizedSource,
      cleanedCode,
      componentNames,
      hasExplicitMount,
      runtimeCode: null,
      diagnostics: dedupedDiagnostics,
      sandpack: null,
    }
  }

  const externalImports = importSpecifiers.filter((specifier) => !isRelativeImport(specifier))
  const unsupportedExternalImports = externalImports.filter(
    (specifier) => !isSimplePreviewSupportedImport(specifier)
  )
  const needsSandpack = unsupportedExternalImports.length > 0

  if (needsSandpack) {
    const dependencies = unsupportedExternalImports.reduce<Record<string, string>>(
      (accumulator, specifier) => {
        accumulator[packageNameFromSpecifier(specifier)] = 'latest'
        return accumulator
      },
      {
        react: '^18.2.0',
        'react-dom': '^18.2.0',
        typescript: '^5.8.2',
      }
    )

    const sandpackSource = buildSandpackSource(normalizedSource, componentNames, hasExplicitMount)

    return {
      kind: 'sandpack-app',
      normalizedSource,
      cleanedCode,
      componentNames,
      hasExplicitMount,
      runtimeCode: null,
      diagnostics: [],
      sandpack: {
        files: {
          '/index.tsx': sandpackSource,
          '/tsconfig.json': JSON.stringify(
            {
              compilerOptions: {
                target: 'es2020',
                jsx: 'react-jsx',
                module: 'esnext',
                moduleResolution: 'node',
                esModuleInterop: true,
                allowSyntheticDefaultImports: true,
                skipLibCheck: true,
              },
            },
            null,
            2
          ),
          '/public/index.html': `<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>Artifact Preview</title>
  </head>
  <body>
    <div id="root"></div>
  </body>
</html>`,
          '/package.json': JSON.stringify(
            {
              main: '/index.tsx',
              dependencies,
            },
            null,
            2
          ),
        },
        dependencies,
        activeFile: '/index.tsx',
        entry: '/index.tsx',
        environment: 'create-react-app',
      },
    }
  }

  return {
    kind: 'simple-preview',
    normalizedSource,
    cleanedCode,
    componentNames,
    hasExplicitMount,
    runtimeCode: transpileResult.outputText,
    diagnostics: [],
    sandpack: null,
  }
}
