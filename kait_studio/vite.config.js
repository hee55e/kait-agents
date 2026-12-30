import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'
import { fileURLToPath } from 'node:url'
import { mobileProductionSurface } from './scripts/mobile-production-surface.mjs'


const isWebSocketUpgradeRequest = (req) =>
  String(req?.headers?.upgrade || '').toLowerCase() === 'websocket'

// Never log request URLs, headers or raw errors: local WebSocket URLs may carry credentials.
const configureProxyDiagnostics = (proxy, { label, ws }) => {
  proxy.on('error', (err, req) => {
    if (ws && err?.code === 'ECONNRESET' && isWebSocketUpgradeRequest(req)) return
    const code = ['ECONNREFUSED', 'ECONNRESET', 'ETIMEDOUT', 'EPIPE'].includes(err?.code)
      ? err.code : 'ERROR'
    console.warn(`[vite proxy:${label}] ${code}`)
  })
}

const MONACO_VSCODE_RESOURCE_PACKAGES = [
  '@codingame/monaco-vscode-theme-defaults-default-extension',
  '@codingame/monaco-vscode-javascript-default-extension',
  '@codingame/monaco-vscode-typescript-language-features-default-extension',
]

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const backendUrl = env.VITE_BACKEND_URL || 'http://127.0.0.1:17801'
  const enableReactCompiler =
    mode === 'production' || env.VITE_REACT_COMPILER_DEV === 'true'
  const desktopAssetsDir = path.resolve(__dirname, '../kait_desktop/assets')
  // The surface contract, parsers and catalog declaration are shared with KAIT Chat. One alias
  // keeps both apps compiling the same single copy instead of drifting into two implementations.
  const surfacePackageDir = path.resolve(__dirname, '../kait_surface/src')

  return {
    plugins: [env.KAIT_MOBILE_HOST ? mobileProductionSurface({host: env.KAIT_MOBILE_HOST, root: path.resolve(__dirname, 'dist')}) : false, react({
      babel: enableReactCompiler
        ? {
            plugins: [
              ['babel-plugin-react-compiler', { target: '19' }],
            ],
          }
        : undefined,
    })],
    // Electron file:// 프로토콜 호환을 위해 상대 경로 사용
    base: './',
    resolve: {
      alias: {
        '@': path.resolve(__dirname, './src'),
        '@kait/surface': surfacePackageDir,
      },
    },
    // NOTE: Manual vendor chunking caused circular imports
    // (e.g. vendor-react <-> vendor-editor) in production bundles.
    // Use Rollup defaults for stable initialization order.
    build: {
      // A persistent `vite build --watch` must never empty dist: the tailnet
      // production surface serves these files live, so emptying would 503 the
      // phone for the whole rebuild. Opt in via KAIT_BUILD_KEEP_OUT_DIR=true.
      emptyOutDir: process.env.KAIT_BUILD_KEEP_OUT_DIR === 'true' ? false : undefined,
      modulePreload: {
        resolveDependencies: (_filename, deps, context) => {
          const hostId = String(context?.hostId || '').replace(/\\/g, '/')
          if (context?.hostType === 'html' && hostId.endsWith('/mobile-public.html')) {
            return []
          }
          if (context?.hostType === 'js' && /\/assets\/mobilePublic-[^/]+\.js$/i.test(hostId)) {
            return []
          }
          return deps
        },
      },
      rollupOptions: {
        input: {
          main: fileURLToPath(new URL('./index.html', import.meta.url)),
          motionAvatarOverlay: fileURLToPath(new URL('./motion-avatar-overlay.html', import.meta.url)),
          mobilePublic: fileURLToPath(new URL('./mobile-public.html', import.meta.url)),
        },
      },
    },
    optimizeDeps: {
      // Keep VSCode default extension packages out of prebundling so their
      // `new URL('./resources/...', import.meta.url)` registrations continue
      // to resolve against the real package location during dev.
      exclude: MONACO_VSCODE_RESOURCE_PACKAGES,
    },
    worker: {
      format: 'es',
    },
    server: {
      host: '127.0.0.1',
      port: 3001,
      allowedHosts: true,
      fs: {
        allow: [
          desktopAssetsDir,
          surfacePackageDir,
          path.resolve(__dirname)
        ],
      },
      proxy: {
        '/api': {
          target: backendUrl,
          changeOrigin: true,
          secure: false,
          ws: true,
          configure: (proxy) => {
            configureProxyDiagnostics(proxy, { label: '/api', target: backendUrl, ws: true })
          },
        },
        '/files': {
          target: backendUrl,
          changeOrigin: true,
          secure: false,
          ws: false,
          configure: (proxy) => {
            configureProxyDiagnostics(proxy, { label: '/files', target: backendUrl, ws: false })
          },
        },
      },
    },
  }
})
