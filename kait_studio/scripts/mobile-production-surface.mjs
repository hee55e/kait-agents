import { existsSync } from 'node:fs'
import path from 'node:path'
import sirv from 'sirv'

/** Keep the actual tailnet app off Vite's reconnect/full-reload transport.
 * Localhost remains a development surface. API/files retain the existing proxy.
 */
export function mobileProductionSurface({ host, root }) {
  // Re-stat files so a successful build is picked up without restarting Vite.
  const serve = sirv(root, { dev: true, etag: true, dotfiles: false })
  return {
    name: 'kait-mobile-production-surface',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const requestHost = String(req.headers.host || '').toLowerCase()
        if (requestHost !== host && requestHost !== `${host}:443`) return next()
        const pathname = (req.url || '/').split('?')[0]
        if (/^\/(api|files)(\/|$)/.test(pathname)) return next()
        if (!existsSync(path.join(root, 'index.html'))) {
          res.writeHead(503, { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store', 'Retry-After': '30' })
          res.end('KAIT Mini build is not ready. Please retry shortly.')
          return
        }
        // Never fall through to source transforms/HMR on a missing built asset.
        serve(req, res, () => {
          res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' })
          res.end('Not found')
        })
      })
    },
  }
}
