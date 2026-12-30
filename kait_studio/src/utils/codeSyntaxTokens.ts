export type CodeSyntaxTokenKind =
  | 'plain'
  | 'keyword'
  | 'string'
  | 'number'
  | 'comment'
  | 'function'
  | 'type'
  | 'property'
  | 'operator'
  | 'punctuation'
  | 'constant'
  | 'tag'
  | 'attribute'

export interface CodeSyntaxToken {
  kind: CodeSyntaxTokenKind
  text: string
}

export const CODE_SYNTAX_HIGHLIGHT_MAX_LINE_LENGTH = 720

const JAVASCRIPT_KEYWORDS = new Set([
  'as',
  'async',
  'await',
  'break',
  'case',
  'catch',
  'class',
  'const',
  'continue',
  'debugger',
  'default',
  'delete',
  'do',
  'else',
  'enum',
  'export',
  'extends',
  'finally',
  'for',
  'from',
  'function',
  'get',
  'if',
  'implements',
  'import',
  'in',
  'instanceof',
  'interface',
  'keyof',
  'let',
  'new',
  'of',
  'private',
  'protected',
  'public',
  'readonly',
  'return',
  'satisfies',
  'set',
  'static',
  'switch',
  'throw',
  'try',
  'type',
  'typeof',
  'var',
  'void',
  'while',
  'yield',
])

const PYTHON_KEYWORDS = new Set([
  'and',
  'as',
  'assert',
  'async',
  'await',
  'break',
  'class',
  'continue',
  'def',
  'del',
  'elif',
  'else',
  'except',
  'finally',
  'for',
  'from',
  'global',
  'if',
  'import',
  'in',
  'is',
  'lambda',
  'nonlocal',
  'not',
  'or',
  'pass',
  'raise',
  'return',
  'try',
  'while',
  'with',
  'yield',
])

const CSS_KEYWORDS = new Set([
  'and',
  'auto',
  'calc',
  'clamp',
  'currentcolor',
  'flex',
  'grid',
  'inherit',
  'initial',
  'linear-gradient',
  'none',
  'not',
  'oklch',
  'relative',
  'rgba',
  'rgb',
  'transparent',
  'unset',
  'var',
])

const COMMON_CONSTANTS = new Set([
  'False',
  'Infinity',
  'NaN',
  'None',
  'True',
  'false',
  'null',
  'true',
  'undefined',
])

const FUNCTION_DECLARATION_PREVIOUS_WORDS = new Set(['def', 'function'])
const TYPE_DECLARATION_PREVIOUS_WORDS = new Set(['class', 'enum', 'interface', 'type'])

function normalizeLanguage(language: string | null | undefined): string {
  const normalized = (language || '').trim().toLowerCase()
  if (!normalized) return 'plaintext'
  if (['js', 'jsx', 'javascript', 'mjs', 'cjs'].includes(normalized)) return 'javascript'
  if (['ts', 'tsx', 'typescript'].includes(normalized)) return 'typescript'
  if (['py', 'python'].includes(normalized)) return 'python'
  if (['sh', 'bash', 'zsh', 'shell'].includes(normalized)) return 'shell'
  if (['yml', 'yaml'].includes(normalized)) return 'yaml'
  if (['md', 'mdx', 'markdown'].includes(normalized)) return 'markdown'
  return normalized
}

function isWhitespace(char: string | undefined): boolean {
  return char === ' ' || char === '\t' || char === '\r' || char === '\n'
}

function isIdentifierStart(char: string | undefined): boolean {
  return !!char && /[A-Za-z_$]/.test(char)
}

function isIdentifierPart(char: string | undefined): boolean {
  return !!char && /[A-Za-z0-9_$-]/.test(char)
}

function isNumberStart(line: string, index: number): boolean {
  const char = line[index]
  const next = line[index + 1]
  return /\d/.test(char) || (char === '.' && !!next && /\d/.test(next))
}

function findNextNonWhitespace(line: string, index: number): string | null {
  for (let cursor = index; cursor < line.length; cursor += 1) {
    if (!isWhitespace(line[cursor])) return line[cursor]
  }
  return null
}

function findPreviousNonWhitespace(line: string, index: number): string | null {
  for (let cursor = index; cursor >= 0; cursor -= 1) {
    if (!isWhitespace(line[cursor])) return line[cursor]
  }
  return null
}

function findPreviousIdentifier(line: string, index: number): string | null {
  let cursor = index
  while (cursor >= 0 && isWhitespace(line[cursor])) cursor -= 1
  const end = cursor + 1
  while (cursor >= 0 && isIdentifierPart(line[cursor])) cursor -= 1
  const start = cursor + 1
  if (start >= end) return null
  return line.slice(start, end)
}

function readStringToken(line: string, start: number): { end: number; text: string } {
  const quote = line[start]
  let cursor = start + 1

  if ((quote === '"' || quote === "'") && line[start + 1] === quote && line[start + 2] === quote) {
    cursor = start + 3
    while (cursor < line.length) {
      if (line[cursor] === quote && line[cursor + 1] === quote && line[cursor + 2] === quote) {
        cursor += 3
        break
      }
      cursor += 1
    }
    return { end: cursor, text: line.slice(start, cursor) }
  }

  while (cursor < line.length) {
    const char = line[cursor]
    if (char === '\\') {
      cursor += 2
      continue
    }
    cursor += 1
    if (char === quote) break
  }

  return { end: cursor, text: line.slice(start, cursor) }
}

function readNumberToken(line: string, start: number): { end: number; text: string } {
  let cursor = start
  while (cursor < line.length && /[\d._A-Fa-fxob]/.test(line[cursor])) cursor += 1
  return { end: cursor, text: line.slice(start, cursor) }
}

function readIdentifierToken(line: string, start: number): { end: number; text: string } {
  let cursor = start + 1
  while (cursor < line.length && isIdentifierPart(line[cursor])) cursor += 1
  return { end: cursor, text: line.slice(start, cursor) }
}

function languageUsesHashComment(language: string): boolean {
  return ['python', 'shell', 'powershell', 'yaml', 'toml', 'ini', 'ruby'].includes(language)
}

function languageUsesSlashComment(language: string): boolean {
  return [
    'javascript',
    'typescript',
    'java',
    'c',
    'cpp',
    'csharp',
    'go',
    'rust',
    'swift',
    'kotlin',
    'scala',
    'css',
    'scss',
    'less',
  ].includes(language)
}

function keywordsForLanguage(language: string): Set<string> {
  if (language === 'python') return PYTHON_KEYWORDS
  if (language === 'css' || language === 'scss' || language === 'less') return CSS_KEYWORDS
  return JAVASCRIPT_KEYWORDS
}

function classifyIdentifier(
  word: string,
  line: string,
  start: number,
  end: number,
  language: string,
): CodeSyntaxTokenKind {
  const previousWord = findPreviousIdentifier(line, start - 1)
  const previousChar = findPreviousNonWhitespace(line, start - 1)
  const nextChar = findNextNonWhitespace(line, end)
  const keywords = keywordsForLanguage(language)

  if (keywords.has(word)) return 'keyword'
  if (COMMON_CONSTANTS.has(word)) return 'constant'
  if (previousWord && FUNCTION_DECLARATION_PREVIOUS_WORDS.has(previousWord)) return 'function'
  if (previousWord && TYPE_DECLARATION_PREVIOUS_WORDS.has(previousWord)) return 'type'
  if (previousChar === '.' || nextChar === ':') return 'property'
  if (nextChar === '(') return 'function'
  if (/^[A-Z][A-Za-z0-9_$]*$/.test(word)) return 'type'
  return 'plain'
}

function pushToken(tokens: CodeSyntaxToken[], kind: CodeSyntaxTokenKind, text: string): void {
  if (!text) return
  const previous = tokens[tokens.length - 1]
  if (previous?.kind === kind) {
    previous.text += text
    return
  }
  tokens.push({ kind, text })
}

function isHighlightableLanguage(language: string): boolean {
  return !['plaintext', 'text', 'log', 'diff'].includes(language)
}

export function tokenizeCodeLineForDisplay(
  line: string,
  language?: string | null,
): CodeSyntaxToken[] {
  const normalizedLanguage = normalizeLanguage(language)

  if (!line || !isHighlightableLanguage(normalizedLanguage) || line.length > CODE_SYNTAX_HIGHLIGHT_MAX_LINE_LENGTH) {
    return [{ kind: 'plain', text: line }]
  }

  const tokens: CodeSyntaxToken[] = []
  let cursor = 0

  while (cursor < line.length) {
    const char = line[cursor]
    const next = line[cursor + 1]

    if (languageUsesSlashComment(normalizedLanguage) && char === '/' && next === '/') {
      pushToken(tokens, 'comment', line.slice(cursor))
      break
    }

    if (languageUsesSlashComment(normalizedLanguage) && char === '/' && next === '*') {
      const closeIndex = line.indexOf('*/', cursor + 2)
      const end = closeIndex >= 0 ? closeIndex + 2 : line.length
      pushToken(tokens, 'comment', line.slice(cursor, end))
      cursor = end
      continue
    }

    if (languageUsesHashComment(normalizedLanguage) && char === '#') {
      pushToken(tokens, 'comment', line.slice(cursor))
      break
    }

    if (char === '<' && line.startsWith('<!--', cursor)) {
      const closeIndex = line.indexOf('-->', cursor + 4)
      const end = closeIndex >= 0 ? closeIndex + 3 : line.length
      pushToken(tokens, 'comment', line.slice(cursor, end))
      cursor = end
      continue
    }

    if (char === '"' || char === "'" || char === '`') {
      const token = readStringToken(line, cursor)
      pushToken(tokens, 'string', token.text)
      cursor = token.end
      continue
    }

    if (isNumberStart(line, cursor)) {
      const token = readNumberToken(line, cursor)
      pushToken(tokens, 'number', token.text)
      cursor = token.end
      continue
    }

    if (isIdentifierStart(char)) {
      const token = readIdentifierToken(line, cursor)
      pushToken(tokens, classifyIdentifier(token.text, line, cursor, token.end, normalizedLanguage), token.text)
      cursor = token.end
      continue
    }

    if (/[+\-*/%=!<>|&?:~^]/.test(char)) {
      pushToken(tokens, 'operator', char)
      cursor += 1
      continue
    }

    if (/[{}[\]().,;]/.test(char)) {
      pushToken(tokens, 'punctuation', char)
      cursor += 1
      continue
    }

    pushToken(tokens, 'plain', char)
    cursor += 1
  }

  return tokens
}
