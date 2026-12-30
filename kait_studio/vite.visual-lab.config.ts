import path from 'node:path'
import { fileURLToPath } from 'node:url'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const rootDirectory = path.dirname(fileURLToPath(import.meta.url))
const visualLabHtml = fileURLToPath(new URL('./visual-lab.html', import.meta.url))

export default defineConfig({
  plugins: [react()],
  base: './',
  resolve: {
    alias: {
      '@': path.resolve(rootDirectory, './src'),
    },
  },
  build: {
    outDir: 'test-results/visual-lab',
    emptyOutDir: true,
    copyPublicDir: false,
    rollupOptions: {
      input: visualLabHtml,
    },
  },
  server: {
    hmr: false,
  },
  preview: {
    host: '127.0.0.1',
    port: 4174,
    strictPort: true,
    allowedHosts: true,
  },
})
