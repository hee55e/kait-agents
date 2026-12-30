/**
 * Shared language mapping utilities for syntax highlighting
 *
 * Provides consistent file extension -> language mapping across:
 * - DiffStyle.jsx (chat blocks)
 * - FileRenderer.jsx (viewport Monaco editor)
 * - Other components needing syntax highlighting
 */

/**
 * Language identifier type for syntax highlighting
 */
export type LanguageId =
  | 'javascript'
  | 'typescript'
  | 'python'
  | 'html'
  | 'css'
  | 'scss'
  | 'less'
  | 'json'
  | 'yaml'
  | 'xml'
  | 'toml'
  | 'ini'
  | 'markdown'
  | 'shell'
  | 'powershell'
  | 'bat'
  | 'c'
  | 'cpp'
  | 'java'
  | 'kotlin'
  | 'scala'
  | 'go'
  | 'rust'
  | 'ruby'
  | 'php'
  | 'csharp'
  | 'fsharp'
  | 'swift'
  | 'lua'
  | 'r'
  | 'sql'
  | 'graphql'
  | 'dockerfile'
  | 'makefile'
  | 'groovy'
  | 'vue'
  | 'svelte'
  | 'astro'
  | 'prisma'
  | 'plaintext';

/**
 * File extension to language mapping record type
 */
export type ExtensionToLanguageMap = Record<string, LanguageId>;

/**
 * Comprehensive file extension to language mapping
 * Monaco and Prism-compatible language identifiers
 */
export const EXT_TO_LANGUAGE: ExtensionToLanguageMap = {
  // JavaScript/TypeScript
  js: 'javascript',
  jsx: 'javascript',
  mjs: 'javascript',
  cjs: 'javascript',
  ts: 'typescript',
  tsx: 'typescript',

  // Python
  py: 'python',
  pyw: 'python',

  // Web
  html: 'html',
  htm: 'html',
  css: 'css',
  scss: 'scss',
  sass: 'scss',
  less: 'less',

  // Data/Config
  json: 'json',
  yaml: 'yaml',
  yml: 'yaml',
  xml: 'xml',
  toml: 'toml',
  ini: 'ini',
  conf: 'ini',
  cfg: 'ini',
  env: 'shell',

  // Markdown
  md: 'markdown',
  mdx: 'markdown',

  // Shell
  sh: 'shell',
  bash: 'shell',
  zsh: 'shell',
  ps1: 'powershell',
  bat: 'bat',
  cmd: 'bat',

  // C/C++
  c: 'c',
  h: 'c',
  cpp: 'cpp',
  hpp: 'cpp',
  cc: 'cpp',
  cxx: 'cpp',

  // JVM
  java: 'java',
  kt: 'kotlin',
  scala: 'scala',

  // Other languages
  go: 'go',
  rs: 'rust',
  rb: 'ruby',
  php: 'php',
  cs: 'csharp',
  fs: 'fsharp',
  swift: 'swift',
  lua: 'lua',
  r: 'r',

  // Database
  sql: 'sql',
  graphql: 'graphql',

  // Docker/DevOps
  dockerfile: 'dockerfile',
  docker: 'dockerfile',

  // Modern frameworks
  vue: 'vue',
  svelte: 'svelte',
  astro: 'astro',

  // Other
  prisma: 'prisma',
  gitignore: 'shell',
};

/**
 * Special filename to language mapping type
 */
type SpecialFilenameMap = Record<string, LanguageId>;

/**
 * Special filename handling (case-insensitive)
 */
const SPECIAL_FILENAMES: SpecialFilenameMap = {
  dockerfile: 'dockerfile',
  makefile: 'makefile',
  gemfile: 'ruby',
  rakefile: 'ruby',
  vagrantfile: 'ruby',
  jenkinsfile: 'groovy',
  procfile: 'yaml',
};

/**
 * Get language identifier from file path
 *
 * @param filePath - Full file path or filename
 * @param fallback - Fallback language if not detected
 * @returns Language identifier for syntax highlighting
 */
export function getLanguageFromPath(
  filePath: string | null | undefined,
  fallback: LanguageId = 'plaintext'
): LanguageId {
  if (!filePath) return fallback;

  const fileName = filePath.split(/[/\\]/).pop()?.toLowerCase() || '';

  // Check special filenames first
  const specialMatch = SPECIAL_FILENAMES[fileName];
  if (specialMatch) return specialMatch;

  // Check .env* files
  if (fileName.startsWith('.env')) return 'shell';

  // Get extension
  const ext = fileName.split('.').pop()?.toLowerCase();
  if (!ext) return fallback;

  return EXT_TO_LANGUAGE[ext] || fallback;
}

/**
 * Monaco-specific language overrides
 */
type MonacoOverrideMap = Partial<Record<LanguageId, string>>;

/**
 * Get Monaco-specific language identifier
 * Monaco uses slightly different identifiers in some cases
 *
 * @param filePath - Full file path or filename
 * @returns Monaco language identifier
 */
export function getMonacoLanguage(filePath: string | null | undefined): string {
  const lang = getLanguageFromPath(filePath);

  // Monaco-specific mappings
  const monacoOverrides: MonacoOverrideMap = {
    shell: 'shell',
    toml: 'ini', // Monaco doesn't have toml, use ini
  };

  return monacoOverrides[lang] || lang;
}

/**
 * Display name mapping type
 */
type DisplayNameMap = Record<string, string>;

/**
 * Get display name for a language (for UI labels)
 *
 * @param lang - Language identifier
 * @returns Human-readable language name
 */
export function getLanguageDisplayName(lang: string): string {
  const displayNames: DisplayNameMap = {
    javascript: 'JavaScript',
    typescript: 'TypeScript',
    python: 'Python',
    html: 'HTML',
    css: 'CSS',
    scss: 'SCSS',
    json: 'JSON',
    yaml: 'YAML',
    markdown: 'Markdown',
    shell: 'Shell',
    powershell: 'PowerShell',
    c: 'C',
    cpp: 'C++',
    csharp: 'C#',
    java: 'Java',
    kotlin: 'Kotlin',
    go: 'Go',
    rust: 'Rust',
    ruby: 'Ruby',
    php: 'PHP',
    swift: 'Swift',
    sql: 'SQL',
    dockerfile: 'Dockerfile',
    vue: 'Vue',
    svelte: 'Svelte',
    plaintext: 'Plain Text',
  };

  return displayNames[lang] || lang.toUpperCase();
}
