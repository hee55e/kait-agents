/**
 * ProjectRenderer - Sandpack based Project Preview
 *
 * Uses @codesandbox/sandpack-react to provide a robust, consistent
 * development environment similar to Google AI Studio or CodeSandbox.
 *
 * Features:
 * - Preview / Code toggle modes
 * - Automatic root directory detection and stripping
 * - Dynamic dependency resolution from package.json
 * - Visual file explorer and code editor
 */
import { useState, useEffect, memo } from 'react'
import {
  SandpackProvider,
  SandpackLayout,
  SandpackCodeEditor,
  SandpackPreview,
  SandpackFileExplorer,
  useSandpack,
} from '@codesandbox/sandpack-react'
import {
  Loader2,
  FolderOpen,
  Code2,
  Layout,
  Play,
  RefreshCw,
  PanelLeft // Icon for sidebar toggle if needed
} from 'lucide-react'
import type { DetectedProject } from '../../../utils/projectDetector'
import { buildFileContentsMap } from '../../../utils/projectDetector'
import { TAILWIND_BROWSER_CDN_URL } from '../../../utils/preview/cdnScripts'
import useStore from '../../../stores/useStore'

// =============================================================================
// Types
// =============================================================================

interface ProjectState {
  project?: DetectedProject
  viewport_id?: string
  [key: string]: unknown
}

interface ViewportInstance {
  id: string
  type: string
  title: string
  state?: ProjectState
}

interface ProjectRendererProps {
  instance?: ViewportInstance
  isActive?: boolean
}

type ViewMode = 'preview' | 'code' | 'split'

// =============================================================================
// Helper Functions
// =============================================================================

/**
 * Map KAIT project type to Sandpack template
 */
function getSandpackTemplate(type: string): "vite-react" | "vite-react-ts" | "static" | "vanilla" | "react" | "react-ts" {
  switch (type) {
    case 'react-vite':
      return 'vite-react-ts'
    case 'react-cra':
      return 'react-ts'
    case 'html':
    case 'single-html':
      return 'static'
    case 'javascript':
    case 'node':
      return 'vanilla'
    default:
      return 'vite-react-ts'
  }
}

/**
 * Find common root directory to strip from paths
 * e.g. ["Root/package.json", "Root/src/App.tsx"] -> "Root/"
 */
function findCommonPrefix(paths: string[]): string {
  if (paths.length === 0) return ''
  const firstPath = paths[0]
  const parts = firstPath.split('/')

  if (parts.length < 2) return '' // No root dir (e.g. just "package.json")

  const potentialRoot = parts[0] + '/'

  // Check if all paths start with this root
  const allMatch = paths.every(p => p.startsWith(potentialRoot))

  return allMatch ? potentialRoot : ''
}

/**
 * Normalize path for Sandpack
 * - Ensures starting slash
 * - Strips common root prefix if provided
 */
function normalizePath(path: string, stripPrefix: string = ''): string {
  let cleanPath = path
  if (stripPrefix && cleanPath.startsWith(stripPrefix)) {
    cleanPath = cleanPath.slice(stripPrefix.length)
  }
  if (!cleanPath.startsWith('/')) {
    cleanPath = '/' + cleanPath
  }
  return cleanPath
}

/**
 * Map project type to Sandpack environment (runtime selection).
 * Avoid Nodebox for Vite due to native binary limitations.
 */
function getSandpackEnvironment(type: string): "static" | "create-react-app" | "parcel" {
  switch (type) {
    case 'html':
    case 'single-html':
      return 'static'
    case 'react-vite':
    case 'react-cra':
      return 'create-react-app'
    case 'javascript':
    case 'node':
    default:
      return 'parcel'
  }
}

// =============================================================================
// Sub-components
// =============================================================================

/**
 * Custom toolbar for switching modes
 */
const ProjectToolbar = ({
  viewMode,
  setViewMode,
  projectName
}: {
  viewMode: ViewMode,
  setViewMode: (m: ViewMode) => void,
  projectName: string
}) => {
  const { sandpack } = useSandpack()

  return (
    <div
      className="flex h-[40px] shrink-0 items-center justify-between border-b px-3 py-2"
      style={{
        backgroundColor: 'var(--viewport-chrome)',
        borderColor: 'var(--viewport-divider)',
      }}
    >
      <div className="flex items-center gap-3">
        <span className="max-w-[200px] truncate text-sm font-medium text-ide-text">
          {projectName}
        </span>
        <span className="rounded-full px-2 py-0.5 text-xs text-ide-muted" style={{ backgroundColor: 'var(--viewport-muted-surface)' }}>
          {sandpack.status === 'running' ? 'Running' : sandpack.status}
        </span>
      </div>

      <div className="flex items-center rounded p-0.5" style={{ backgroundColor: 'var(--viewport-muted-surface)' }}>
        <button
          onClick={() => setViewMode('preview')}
          className={`flex items-center gap-1.5 px-3 py-1 rounded text-xs font-medium transition-colors ${viewMode === 'preview'
              ? 'bg-ide-accent text-white'
              : 'text-ide-muted hover:text-ide-text'
            }`}
        >
          <Play size={12} />
          Preview
        </button>
        <button
          onClick={() => setViewMode('code')}
          className={`flex items-center gap-1.5 px-3 py-1 rounded text-xs font-medium transition-colors ${viewMode === 'code'
              ? 'bg-ide-accent text-white'
              : 'text-ide-muted hover:text-ide-text'
            }`}
        >
          <Code2 size={12} />
          Code
        </button>
        {/* Optional Split View */}
        <button
          onClick={() => setViewMode('split')}
          className={`flex items-center gap-1.5 px-3 py-1 rounded text-xs font-medium transition-colors ${viewMode === 'split'
              ? 'bg-ide-accent text-white'
              : 'text-ide-muted hover:text-ide-text'
            }`}
          title="Split View"
        >
          <Layout size={12} />
        </button>
      </div>
    </div>
  )
}

// =============================================================================
// Main Component
// =============================================================================

function ProjectRenderer({ instance, isActive }: ProjectRendererProps) {
  const state = instance?.state as ProjectState | undefined
  const project = state?.project
  const currentTheme = useStore((store) => store.theme)

  const [files, setFiles] = useState<Record<string, string> | null>(null)
  const [dependencies, setDependencies] = useState<Record<string, string>>({})
  const [isLoading, setIsLoading] = useState(true)
  const [viewMode, setViewMode] = useState<ViewMode>('preview')
  const [entryPoint, setEntryPoint] = useState<string | undefined>(undefined)
  const [bundlerEntry, setBundlerEntry] = useState<string | undefined>(undefined)
  const [sandpackEnvironment, setSandpackEnvironment] = useState<"static" | "create-react-app" | "parcel">('parcel')

  // Load file contents
  useEffect(() => {
    if (!project) return
    const proj = project

    async function loadContents() {
      setIsLoading(true)
      try {
        const contentsMap = await buildFileContentsMap(proj.files)

        // Path Normalization: Check for common root folder (e.g. "MyProject/") and strip it
        // Sandpack expects files at root "/"
        const rawPaths = Array.from(contentsMap.keys())
        const commonPrefix = findCommonPrefix(rawPaths)
        console.log('[ProjectRenderer] Stripping path prefix:', commonPrefix)

        const sandpackFiles: Record<string, string> = {}

        contentsMap.forEach((content, path) => {
          const cleanPath = normalizePath(path, commonPrefix)
          sandpackFiles[cleanPath] = content
        })

        // 1. Dependencies handling
        let detectedDeps: Record<string, string> = {
          "react": "^18.2.0",
          "react-dom": "^18.2.0",
          "lucide-react": "latest",
          "recharts": "latest",
          "clsx": "latest",
          "tailwind-merge": "latest",
          "framer-motion": "latest",
          "motion": "latest",
          "react-router-dom": "latest",
          "react-is": "latest",
          "@vitejs/plugin-react": "latest",
          "vite": "^5",
        }

        let pkgJson: any = { dependencies: {}, devDependencies: {}, overrides: {} }

        // Start with existing package.json if it exists
        if (sandpackFiles['/package.json']) {
          try {
            pkgJson = JSON.parse(sandpackFiles['/package.json'])
            // Merge dependencies for sandpack customSetup (secondary check)
            detectedDeps = { ...detectedDeps, ...pkgJson.dependencies, ...pkgJson.devDependencies }
          } catch (e) {
            console.warn("Failed to parse package.json", e)
          }
        }

        // Ensure dependencies are in the file content so Sandpack sees them
        pkgJson.dependencies = {
          ...pkgJson.dependencies,
        }

        // Update package.json string in the virtual file system
        sandpackFiles['/package.json'] = JSON.stringify(pkgJson, null, 2)
        setDependencies(detectedDeps)

        // 2. Determine Entry Point
        let activeEntry = proj.entryPoint ? normalizePath(proj.entryPoint, commonPrefix) : undefined

        const sandpackEnv = getSandpackEnvironment(proj.type)

        // Configuration & Entry handling for Vite templates
        const tpl = getSandpackTemplate(proj.type)

        if (tpl === 'vite-react' || tpl === 'vite-react-ts') {
          // Verify index.html existence
          if (!sandpackFiles['/index.html']) {
            // Find a valid entry file if none designated
            if (!activeEntry || !sandpackFiles[activeEntry]) {
              const candidates = [
                '/src/main.tsx', '/src/main.jsx',
                '/src/index.tsx', '/src/index.jsx',
                '/src/App.tsx', '/src/App.jsx',
                '/main.tsx', '/index.tsx'
              ]
              activeEntry = candidates.find(c => sandpackFiles[c])
            }

            // Create minimal boilerplate if totally missing
            if (!activeEntry) {
              activeEntry = '/src/main.tsx'
              sandpackFiles['/src/main.tsx'] = `import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import './index.css'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)`
              if (!sandpackFiles['/src/App.tsx']) {
                sandpackFiles['/src/App.tsx'] = `export default function App() {
  return (
    <div className="min-h-screen bg-gray-900 text-white flex items-center justify-center">
      <div className="text-center">
        <h1 className="text-4xl font-bold mb-4">Hello KAIT</h1>
        <p className="text-gray-400">Project structure auto-generated.</p>
      </div>
    </div>
  )
}`
              }
            }

            // Inject index.html
            sandpackFiles['/index.html'] = `<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>${proj.name}</title>
    <script src="${TAILWIND_BROWSER_CDN_URL}"></script>
  </head>
  <body>
    <div id="root"></div>
    <script type="module" src="${activeEntry}"></script>
  </body>
</html>`
          }

          // Ensure vite.config.ts
          if (!sandpackFiles['/vite.config.ts'] && !sandpackFiles['/vite.config.js']) {
            sandpackFiles['/vite.config.ts'] = `import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
})`
          }
        } else if ((proj.type === 'html' || proj.type === 'single-html') && !sandpackFiles['/index.html']) {
          // Handle static HTML
          if (activeEntry && sandpackFiles[activeEntry] && activeEntry !== '/index.html') {
            sandpackFiles['/index.html'] = sandpackFiles[activeEntry]
          }
        }

        // 3. Runtime fallback for Vite projects (avoid Nodebox)
        let runtimeEntry = activeEntry
        if (sandpackEnv === 'create-react-app') {
          const hasTs =
            Object.keys(sandpackFiles).some(p => p.endsWith('.ts') || p.endsWith('.tsx')) ||
            !!sandpackFiles['/tsconfig.json'] ||
            !!sandpackFiles['/tsconfig.app.json']
          const entryExt = hasTs ? 'tsx' : 'jsx'
          const craEntryPath = `/index.${entryExt}`
          const hasCraEntry = !!sandpackFiles[`/index.tsx`] || !!sandpackFiles[`/index.jsx`]

          const entryCandidates = [
            '/src/main.tsx', '/src/main.jsx',
            '/src/index.tsx', '/src/index.jsx',
            '/src/App.tsx', '/src/App.jsx',
            '/App.tsx', '/App.jsx'
          ]
          const targetEntry = entryCandidates.find(c => sandpackFiles[c])

          if (!hasCraEntry) {
            if (targetEntry) {
              sandpackFiles[craEntryPath] = `import "${targetEntry}"`
            } else {
              sandpackFiles[craEntryPath] = `import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)`
              if (!sandpackFiles['/App.tsx'] && !sandpackFiles['/App.jsx']) {
                sandpackFiles['/App.tsx'] = `export default function App() {
  return (
    <div className="min-h-screen bg-gray-900 text-white flex items-center justify-center">
      <div className="text-center">
        <h1 className="text-4xl font-bold mb-4">Hello KAIT</h1>
        <p className="text-gray-400">Project structure auto-generated.</p>
      </div>
    </div>
  )
}`
              }
            }
          }

          if (!sandpackFiles['/public/index.html']) {
            sandpackFiles['/public/index.html'] = `<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>${proj.name}</title>
  </head>
  <body>
    <div id="root"></div>
  </body>
</html>`
          }

          runtimeEntry = hasCraEntry ? (sandpackFiles['/index.tsx'] ? '/index.tsx' : '/index.jsx') : craEntryPath
          if (!pkgJson.main) {
            pkgJson.main = runtimeEntry
            sandpackFiles['/package.json'] = JSON.stringify(pkgJson, null, 2)
          }
        }

        setFiles(sandpackFiles)
        setEntryPoint(activeEntry)
        setBundlerEntry(runtimeEntry)
        setSandpackEnvironment(sandpackEnv)

      } catch (err) {
        console.error('[ProjectRenderer] Failed to load contents:', err)
      } finally {
        setIsLoading(false)
      }
    }

    loadContents()
  }, [project])

  // Empty state
  if (!project) {
    return (
      <div className="flex-1 flex items-center justify-center text-ide-muted" style={{ backgroundColor: 'var(--viewport-surface)' }}>
        <div className="text-center">
          <FolderOpen size={48} className="mx-auto mb-4 opacity-30" />
          <div className="text-lg">No Project Loaded</div>
          <div className="text-sm mt-2">Drop a folder or file to preview</div>
        </div>
      </div>
    )
  }

  // Loading state
  if (isLoading || !files) {
    return (
      <div className="flex-1 flex items-center justify-center" style={{ backgroundColor: 'var(--viewport-surface)' }}>
        <div className="flex items-center gap-3 text-ide-muted">
          <Loader2 size={24} className="animate-spin" />
          <span>Setting up environment...</span>
        </div>
      </div>
    )
  }

  return (
    <div className="h-full w-full flex flex-col overflow-hidden" style={{ backgroundColor: 'var(--viewport-surface)' }}>
      <SandpackProvider
        key={project?.name} // Remount on project change
        theme={currentTheme === 'light' ? 'light' : 'dark'}
        files={files}
        options={{
          visibleFiles: Object.keys(files),
          activeFile: entryPoint,
          classes: {
            "sp-wrapper": "!h-full !flex !flex-col",
            "sp-layout": "!h-full !flex-1 !border-none !rounded-none",
            "sp-tab-button": "!text-[var(--text-secondary)] !bg-transparent",
          },
          externalResources: [TAILWIND_BROWSER_CDN_URL]
        }}
        customSetup={{
          dependencies: dependencies,
          environment: sandpackEnvironment,
          entry: bundlerEntry,
        }}
      >
        <ProjectToolbar
          viewMode={viewMode}
          setViewMode={setViewMode}
          projectName={project?.name}
        />

        <div className="flex-1 overflow-hidden relative">
          <SandpackLayout className="!h-full !border-none !rounded-none !bg-transparent">

            {/* Preview Mode */}
            <div className={`h-full w-full ${viewMode === 'preview' ? 'block' : 'hidden'}`}>
              <SandpackPreview
                showNavigator
                showRefreshButton
                showOpenInCodeSandbox={false}
                showSandpackErrorOverlay
                style={{ height: '100%' }}
              />
            </div>

            {/* Code Mode */}
            <div className={`h-full w-full flex ${viewMode === 'code' ? 'block' : 'hidden'}`}>
              <div className="h-full border-r" style={{ width: '220px', borderColor: 'var(--viewport-divider)' }}>
                <SandpackFileExplorer autoHiddenFiles={true} />
              </div>
              <div className="flex-1 h-full">
                <SandpackCodeEditor
                  showTabs
                  showLineNumbers
                  showInlineErrors
                  wrapContent
                  closableTabs
                  style={{ height: '100%' }}
                />
              </div>
            </div>

            {/* Split Mode (Optional Power User feature) */}
            <div className={`h-full w-full flex ${viewMode === 'split' ? 'block' : 'hidden'}`}>
              <div className="hidden h-full border-r lg:block" style={{ width: '200px', borderColor: 'var(--viewport-divider)' }}>
                <SandpackFileExplorer autoHiddenFiles={true} />
              </div>
              <div className="flex-1 h-full flex">
                <SandpackCodeEditor
                  showTabs={false}
                  showLineNumbers
                  style={{ height: '100%', width: '50%' }}
                />
                <SandpackPreview
                  showNavigator={false}
                  showRefreshButton
                  style={{ height: '100%', width: '50%' }}
                />
              </div>
            </div>

          </SandpackLayout>
        </div>
      </SandpackProvider>
    </div>
  )
}

export default memo(ProjectRenderer)
