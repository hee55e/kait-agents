import angularIcon from 'material-icon-theme/icons/angular.svg?raw'
import astroIcon from 'material-icon-theme/icons/astro.svg?raw'
import audioIcon from 'material-icon-theme/icons/audio.svg?raw'
import bunIcon from 'material-icon-theme/icons/bun.svg?raw'
import cIcon from 'material-icon-theme/icons/c.svg?raw'
import clojureIcon from 'material-icon-theme/icons/clojure.svg?raw'
import cppIcon from 'material-icon-theme/icons/cpp.svg?raw'
import csharpIcon from 'material-icon-theme/icons/csharp.svg?raw'
import cssIcon from 'material-icon-theme/icons/css.svg?raw'
import dartIcon from 'material-icon-theme/icons/dart.svg?raw'
import databaseIcon from 'material-icon-theme/icons/database.svg?raw'
import denoIcon from 'material-icon-theme/icons/deno.svg?raw'
import dockerIcon from 'material-icon-theme/icons/docker.svg?raw'
import documentIcon from 'material-icon-theme/icons/document.svg?raw'
import editorconfigIcon from 'material-icon-theme/icons/editorconfig.svg?raw'
import eslintIcon from 'material-icon-theme/icons/eslint.svg?raw'
import fileIcon from 'material-icon-theme/icons/file.svg?raw'

import folderIcon from 'material-icon-theme/icons/folder.svg?raw'
import gitIcon from 'material-icon-theme/icons/git.svg?raw'
import goIcon from 'material-icon-theme/icons/go.svg?raw'
import gradleIcon from 'material-icon-theme/icons/gradle.svg?raw'
import graphqlIcon from 'material-icon-theme/icons/graphql.svg?raw'
import htmlIcon from 'material-icon-theme/icons/html.svg?raw'
import imageIcon from 'material-icon-theme/icons/image.svg?raw'
import javaIcon from 'material-icon-theme/icons/java.svg?raw'
import javascriptIcon from 'material-icon-theme/icons/javascript.svg?raw'
import jsconfigIcon from 'material-icon-theme/icons/jsconfig.svg?raw'
import jsonIcon from 'material-icon-theme/icons/json.svg?raw'
import kotlinIcon from 'material-icon-theme/icons/kotlin.svg?raw'
import licenseIcon from 'material-icon-theme/icons/license.svg?raw'
import lockIcon from 'material-icon-theme/icons/lock.svg?raw'
import luaIcon from 'material-icon-theme/icons/lua.svg?raw'
import markdownIcon from 'material-icon-theme/icons/markdown.svg?raw'
import mdxIcon from 'material-icon-theme/icons/mdx.svg?raw'
import nextIcon from 'material-icon-theme/icons/next.svg?raw'
import nodejsIcon from 'material-icon-theme/icons/nodejs.svg?raw'
import npmIcon from 'material-icon-theme/icons/npm.svg?raw'
import nuxtIcon from 'material-icon-theme/icons/nuxt.svg?raw'
import pdfIcon from 'material-icon-theme/icons/pdf.svg?raw'
import phpIcon from 'material-icon-theme/icons/php.svg?raw'
import pnpmIcon from 'material-icon-theme/icons/pnpm.svg?raw'
import postcssIcon from 'material-icon-theme/icons/postcss.svg?raw'
import powershellIcon from 'material-icon-theme/icons/powershell.svg?raw'
import prettierIcon from 'material-icon-theme/icons/prettier.svg?raw'
import prismaIcon from 'material-icon-theme/icons/prisma.svg?raw'
import pythonIcon from 'material-icon-theme/icons/python.svg?raw'
import reactIcon from 'material-icon-theme/icons/react.svg?raw'
import reactTsIcon from 'material-icon-theme/icons/react_ts.svg?raw'
import readmeIcon from 'material-icon-theme/icons/readme.svg?raw'
import remixIcon from 'material-icon-theme/icons/remix.svg?raw'
import rollupIcon from 'material-icon-theme/icons/rollup.svg?raw'
import rubyIcon from 'material-icon-theme/icons/ruby.svg?raw'
import rustIcon from 'material-icon-theme/icons/rust.svg?raw'
import sassIcon from 'material-icon-theme/icons/sass.svg?raw'
import shellIcon from 'material-icon-theme/icons/console.svg?raw'
import solidityIcon from 'material-icon-theme/icons/solidity.svg?raw'
import svelteIcon from 'material-icon-theme/icons/svelte.svg?raw'
import swiftIcon from 'material-icon-theme/icons/swift.svg?raw'
import tailwindIcon from 'material-icon-theme/icons/tailwindcss.svg?raw'
import terraformIcon from 'material-icon-theme/icons/terraform.svg?raw'
import tomlIcon from 'material-icon-theme/icons/toml.svg?raw'
import tsconfigIcon from 'material-icon-theme/icons/tsconfig.svg?raw'
import typescriptIcon from 'material-icon-theme/icons/typescript.svg?raw'
import videoIcon from 'material-icon-theme/icons/video.svg?raw'
import viteIcon from 'material-icon-theme/icons/vite.svg?raw'
import vitestIcon from 'material-icon-theme/icons/vitest.svg?raw'
import vueIcon from 'material-icon-theme/icons/vue.svg?raw'
import webpackIcon from 'material-icon-theme/icons/webpack.svg?raw'
import xmlIcon from 'material-icon-theme/icons/xml.svg?raw'
import yamlIcon from 'material-icon-theme/icons/yaml.svg?raw'
import yarnIcon from 'material-icon-theme/icons/yarn.svg?raw'

import type { MarkdownFileReference, MarkdownFileReferenceKind } from './fileReferences'

export interface FileReferenceIconSource {
  svg: string
  iconId: string
}

export interface FileReferenceIconLookup {
  fileName: string
  extension?: string | null
  kind?: MarkdownFileReferenceKind | null
}

export const FILE_REFERENCE_ICON_CLASSNAME = 'markdown-file-reference__material-icon'

const EXTENSION_ICON_SVG: Record<string, FileReferenceIconSource> = {
  astro: { iconId: 'astro', svg: astroIcon },
  bash: { iconId: 'console', svg: shellIcon },
  bat: { iconId: 'console', svg: shellIcon },
  c: { iconId: 'c', svg: cIcon },
  cc: { iconId: 'cpp', svg: cppIcon },
  cjs: { iconId: 'javascript', svg: javascriptIcon },
  clj: { iconId: 'clojure', svg: clojureIcon },
  cljs: { iconId: 'clojure', svg: clojureIcon },
  cljc: { iconId: 'clojure', svg: clojureIcon },
  cmd: { iconId: 'console', svg: shellIcon },
  conf: { iconId: 'document', svg: documentIcon },
  config: { iconId: 'document', svg: documentIcon },
  cpp: { iconId: 'cpp', svg: cppIcon },
  cs: { iconId: 'csharp', svg: csharpIcon },
  css: { iconId: 'css', svg: cssIcon },
  cts: { iconId: 'typescript', svg: typescriptIcon },
  csv: { iconId: 'database', svg: databaseIcon },
  dart: { iconId: 'dart', svg: dartIcon },
  db: { iconId: 'database', svg: databaseIcon },
  doc: { iconId: 'document', svg: documentIcon },
  docx: { iconId: 'document', svg: documentIcon },
  env: { iconId: 'document', svg: documentIcon },
  go: { iconId: 'go', svg: goIcon },
  gql: { iconId: 'graphql', svg: graphqlIcon },
  graphql: { iconId: 'graphql', svg: graphqlIcon },
  h: { iconId: 'c', svg: cIcon },
  hpp: { iconId: 'cpp', svg: cppIcon },
  htm: { iconId: 'html', svg: htmlIcon },
  html: { iconId: 'html', svg: htmlIcon },
  ini: { iconId: 'document', svg: documentIcon },
  ipynb: { iconId: 'python', svg: pythonIcon },
  java: { iconId: 'java', svg: javaIcon },
  jpeg: { iconId: 'image', svg: imageIcon },
  jpg: { iconId: 'image', svg: imageIcon },
  js: { iconId: 'javascript', svg: javascriptIcon },
  json: { iconId: 'json', svg: jsonIcon },
  jsonc: { iconId: 'json', svg: jsonIcon },
  jsonl: { iconId: 'json', svg: jsonIcon },
  jsx: { iconId: 'react', svg: reactIcon },
  kt: { iconId: 'kotlin', svg: kotlinIcon },
  kts: { iconId: 'kotlin', svg: kotlinIcon },
  lock: { iconId: 'lock', svg: lockIcon },
  log: { iconId: 'document', svg: documentIcon },
  lua: { iconId: 'lua', svg: luaIcon },
  m4a: { iconId: 'audio', svg: audioIcon },
  m4v: { iconId: 'video', svg: videoIcon },
  markdown: { iconId: 'markdown', svg: markdownIcon },
  md: { iconId: 'markdown', svg: markdownIcon },
  mdx: { iconId: 'mdx', svg: mdxIcon },
  mjs: { iconId: 'javascript', svg: javascriptIcon },
  mov: { iconId: 'video', svg: videoIcon },
  mp3: { iconId: 'audio', svg: audioIcon },
  mp4: { iconId: 'video', svg: videoIcon },
  mts: { iconId: 'typescript', svg: typescriptIcon },
  pdf: { iconId: 'pdf', svg: pdfIcon },
  php: { iconId: 'php', svg: phpIcon },
  png: { iconId: 'image', svg: imageIcon },
  ps1: { iconId: 'powershell', svg: powershellIcon },
  py: { iconId: 'python', svg: pythonIcon },
  rb: { iconId: 'ruby', svg: rubyIcon },
  rs: { iconId: 'rust', svg: rustIcon },
  sass: { iconId: 'sass', svg: sassIcon },
  scss: { iconId: 'sass', svg: sassIcon },
  sh: { iconId: 'console', svg: shellIcon },
  sol: { iconId: 'solidity', svg: solidityIcon },
  sql: { iconId: 'database', svg: databaseIcon },
  sqlite: { iconId: 'database', svg: databaseIcon },
  svelte: { iconId: 'svelte', svg: svelteIcon },
  svg: { iconId: 'image', svg: imageIcon },
  swift: { iconId: 'swift', svg: swiftIcon },
  tf: { iconId: 'terraform', svg: terraformIcon },
  tfvars: { iconId: 'terraform', svg: terraformIcon },
  toml: { iconId: 'toml', svg: tomlIcon },
  ts: { iconId: 'typescript', svg: typescriptIcon },
  tsx: { iconId: 'react_ts', svg: reactTsIcon },
  txt: { iconId: 'document', svg: documentIcon },
  vue: { iconId: 'vue', svg: vueIcon },
  wav: { iconId: 'audio', svg: audioIcon },
  webm: { iconId: 'video', svg: videoIcon },
  xls: { iconId: 'database', svg: databaseIcon },
  xlsx: { iconId: 'database', svg: databaseIcon },
  xml: { iconId: 'xml', svg: xmlIcon },
  yaml: { iconId: 'yaml', svg: yamlIcon },
  yml: { iconId: 'yaml', svg: yamlIcon },
  zsh: { iconId: 'console', svg: shellIcon },
}

const FILE_NAME_ICON_SVG: Record<string, FileReferenceIconSource> = {
  '.dockerignore': { iconId: 'docker', svg: dockerIcon },
  '.editorconfig': { iconId: 'editorconfig', svg: editorconfigIcon },
  '.eslintignore': { iconId: 'eslint', svg: eslintIcon },
  '.eslintrc': { iconId: 'eslint', svg: eslintIcon },
  '.eslintrc.cjs': { iconId: 'eslint', svg: eslintIcon },
  '.eslintrc.js': { iconId: 'eslint', svg: eslintIcon },
  '.eslintrc.json': { iconId: 'eslint', svg: eslintIcon },
  '.eslintrc.mjs': { iconId: 'eslint', svg: eslintIcon },
  '.gitattributes': { iconId: 'git', svg: gitIcon },
  '.gitignore': { iconId: 'git', svg: gitIcon },
  '.gitmodules': { iconId: 'git', svg: gitIcon },
  '.prettierignore': { iconId: 'prettier', svg: prettierIcon },
  '.prettierrc': { iconId: 'prettier', svg: prettierIcon },
  '.prettierrc.cjs': { iconId: 'prettier', svg: prettierIcon },
  '.prettierrc.js': { iconId: 'prettier', svg: prettierIcon },
  '.prettierrc.json': { iconId: 'prettier', svg: prettierIcon },
  '.prettierrc.mjs': { iconId: 'prettier', svg: prettierIcon },
  'angular.json': { iconId: 'angular', svg: angularIcon },
  'astro.config.js': { iconId: 'astro', svg: astroIcon },
  'astro.config.mjs': { iconId: 'astro', svg: astroIcon },
  'astro.config.ts': { iconId: 'astro', svg: astroIcon },
  'bun.lock': { iconId: 'bun', svg: bunIcon },
  'bun.lockb': { iconId: 'bun', svg: bunIcon },
  'cargo.lock': { iconId: 'lock', svg: lockIcon },
  'cargo.toml': { iconId: 'rust', svg: rustIcon },
  'deno.json': { iconId: 'deno', svg: denoIcon },
  'deno.jsonc': { iconId: 'deno', svg: denoIcon },
  'deno.lock': { iconId: 'deno', svg: denoIcon },
  'docker-compose.yaml': { iconId: 'docker', svg: dockerIcon },
  'docker-compose.yml': { iconId: 'docker', svg: dockerIcon },
  'dockerfile': { iconId: 'docker', svg: dockerIcon },
  'eslint.config.cjs': { iconId: 'eslint', svg: eslintIcon },
  'eslint.config.js': { iconId: 'eslint', svg: eslintIcon },
  'eslint.config.mjs': { iconId: 'eslint', svg: eslintIcon },
  'eslint.config.ts': { iconId: 'eslint', svg: eslintIcon },
  'go.mod': { iconId: 'go', svg: goIcon },
  'go.sum': { iconId: 'go', svg: goIcon },
  'gradle.properties': { iconId: 'gradle', svg: gradleIcon },
  'jsconfig.json': { iconId: 'jsconfig', svg: jsconfigIcon },
  'license': { iconId: 'license', svg: licenseIcon },
  'license.md': { iconId: 'license', svg: licenseIcon },
  'next.config.js': { iconId: 'next', svg: nextIcon },
  'next.config.mjs': { iconId: 'next', svg: nextIcon },
  'next.config.ts': { iconId: 'next', svg: nextIcon },
  'nuxt.config.js': { iconId: 'nuxt', svg: nuxtIcon },
  'nuxt.config.ts': { iconId: 'nuxt', svg: nuxtIcon },
  'package-lock.json': { iconId: 'npm', svg: npmIcon },
  'package.json': { iconId: 'nodejs', svg: nodejsIcon },
  'pnpm-lock.yaml': { iconId: 'pnpm', svg: pnpmIcon },
  'pom.xml': { iconId: 'java', svg: javaIcon },
  'postcss.config.cjs': { iconId: 'postcss', svg: postcssIcon },
  'postcss.config.js': { iconId: 'postcss', svg: postcssIcon },
  'postcss.config.mjs': { iconId: 'postcss', svg: postcssIcon },
  'postcss.config.ts': { iconId: 'postcss', svg: postcssIcon },
  'prettier.config.cjs': { iconId: 'prettier', svg: prettierIcon },
  'prettier.config.js': { iconId: 'prettier', svg: prettierIcon },
  'prettier.config.mjs': { iconId: 'prettier', svg: prettierIcon },
  'prettier.config.ts': { iconId: 'prettier', svg: prettierIcon },
  'pyproject.toml': { iconId: 'python', svg: pythonIcon },
  'readme': { iconId: 'readme', svg: readmeIcon },
  'readme.markdown': { iconId: 'readme', svg: readmeIcon },
  'readme.md': { iconId: 'readme', svg: readmeIcon },
  'remix.config.js': { iconId: 'remix', svg: remixIcon },
  'remix.config.ts': { iconId: 'remix', svg: remixIcon },
  'requirements.txt': { iconId: 'python', svg: pythonIcon },
  'rollup.config.js': { iconId: 'rollup', svg: rollupIcon },
  'rollup.config.mjs': { iconId: 'rollup', svg: rollupIcon },
  'rollup.config.ts': { iconId: 'rollup', svg: rollupIcon },
  'settings.gradle': { iconId: 'gradle', svg: gradleIcon },
  'settings.gradle.kts': { iconId: 'gradle', svg: gradleIcon },
  'tailwind.config.cjs': { iconId: 'tailwindcss', svg: tailwindIcon },
  'tailwind.config.js': { iconId: 'tailwindcss', svg: tailwindIcon },
  'tailwind.config.mjs': { iconId: 'tailwindcss', svg: tailwindIcon },
  'tailwind.config.ts': { iconId: 'tailwindcss', svg: tailwindIcon },
  'tsconfig.json': { iconId: 'tsconfig', svg: tsconfigIcon },
  'vite.config.js': { iconId: 'vite', svg: viteIcon },
  'vite.config.mjs': { iconId: 'vite', svg: viteIcon },
  'vite.config.ts': { iconId: 'vite', svg: viteIcon },
  'vitest.config.js': { iconId: 'vitest', svg: vitestIcon },
  'vitest.config.mjs': { iconId: 'vitest', svg: vitestIcon },
  'vitest.config.ts': { iconId: 'vitest', svg: vitestIcon },
  'webpack.config.js': { iconId: 'webpack', svg: webpackIcon },
  'webpack.config.ts': { iconId: 'webpack', svg: webpackIcon },
  'yarn.lock': { iconId: 'yarn', svg: yarnIcon },
}

const KIND_ICON_SVG: Record<MarkdownFileReferenceKind, FileReferenceIconSource> = {
  image: { iconId: 'image', svg: imageIcon },
  video: { iconId: 'video', svg: videoIcon },
  audio: { iconId: 'audio', svg: audioIcon },
  pdf: { iconId: 'pdf', svg: pdfIcon },
  document: { iconId: 'document', svg: documentIcon },
  markdown: { iconId: 'markdown', svg: markdownIcon },
  code: { iconId: 'typescript', svg: typescriptIcon },
  html: { iconId: 'html', svg: htmlIcon },
  text: { iconId: 'document', svg: documentIcon },
  file: { iconId: 'file', svg: fileIcon },
}

function basenameFromPathLike(pathLike: string): string {
  const normalized = pathLike.replace(/\\/g, '/')
  const segments = normalized.split('/').filter(Boolean)
  return segments[segments.length - 1] || pathLike
}

function extensionFromFileName(fileName: string): string | null {
  const match = fileName.match(/\.([A-Za-z0-9][A-Za-z0-9_-]{0,20})$/)
  return match ? match[1].toLowerCase() : null
}

export function resolveFileIconSource({
  fileName,
  extension,
  kind = 'file',
}: FileReferenceIconLookup): FileReferenceIconSource {
  const fileNameKey = fileName.toLowerCase()
  const extensionKey = (extension || extensionFromFileName(fileName) || '').toLowerCase()

  return FILE_NAME_ICON_SVG[fileNameKey]
    || EXTENSION_ICON_SVG[extensionKey]
    || (kind ? KIND_ICON_SVG[kind] : undefined)
    || { iconId: 'file', svg: fileIcon }
}

export function resolveFileIconSourceFromPath(pathLike: string, kind: MarkdownFileReferenceKind = 'file'): FileReferenceIconSource {
  const fileName = basenameFromPathLike(pathLike)
  return resolveFileIconSource({ fileName, extension: extensionFromFileName(fileName), kind })
}

export function resolveFileReferenceIconSource(reference: MarkdownFileReference): FileReferenceIconSource {
  if (reference.action === 'reveal' && !reference.extension) {
    return { iconId: 'folder', svg: folderIcon }
  }
  return resolveFileIconSource({
    fileName: reference.fileName,
    extension: reference.extension,
    kind: reference.kind,
  })
}
