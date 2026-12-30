import type { ProjectType } from './types'

export const PREVIEWABLE_EXTENSIONS = new Set([
  '.html', '.htm',
  '.md', '.markdown',
  '.svg',
  '.jsx', '.tsx',
])

export const CODE_EXTENSIONS = new Set([
  '.js', '.ts', '.jsx', '.tsx',
  '.css', '.scss', '.less',
  '.json', '.yaml', '.yml',
  '.py', '.rb', '.go', '.rs',
  '.java', '.kt', '.swift',
  '.c', '.cpp', '.h', '.hpp',
  '.sh', '.bash', '.zsh',
  '.sql', '.graphql',
  '.xml', '.toml',
])

export const IMAGE_EXTENSIONS = new Set([
  '.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.ico',
])

export const MEDIA_EXTENSIONS = new Set([
  '.mp4', '.webm', '.ogg', '.mp3', '.wav',
])

export const UNSUPPORTED_EXTENSIONS = new Set([
  '.exe', '.dll', '.so', '.dylib',
  '.zip', '.tar', '.gz', '.rar', '.7z',
  '.pdf', '.doc', '.docx', '.xls', '.xlsx',
  '.bin', '.dat',
])

export const IGNORED_PATTERNS = [
  'node_modules',
  '.git',
  '.vscode',
  '.idea',
  'dist',
  'build',
  '.cache',
  '__pycache__',
  '.DS_Store',
  'Thumbs.db',
]

export const PROJECT_TYPE_LABELS: Record<ProjectType, string> = {
  'react-vite': 'React + Vite',
  'react-cra': 'React',
  'html': 'HTML Project',
  'single-html': 'HTML File',
  'single-markdown': 'Markdown',
  'single-svg': 'SVG',
  'single-code': 'Code',
  'single-image': 'Image',
  'single-media': 'Media',
  'unsupported': 'Unsupported',
}

export const PROJECT_TYPE_ICONS: Record<ProjectType, string> = {
  'react-vite': 'Atom',
  'react-cra': 'Atom',
  'html': 'Globe',
  'single-html': 'FileCode',
  'single-markdown': 'FileText',
  'single-svg': 'Image',
  'single-code': 'Code',
  'single-image': 'Image',
  'single-media': 'Film',
  'unsupported': 'FileX',
}
