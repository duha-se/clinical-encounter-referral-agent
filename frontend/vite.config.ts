import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

// The API runs separately (uvicorn api.main:app, port 8000). In development Vite forwards /api to it, so the
// browser sees one origin and the session cookie stays SameSite=Strict. RAFIQ_API overrides the address.
declare const process: { env: Record<string, string | undefined> }  // no @types/node needed
const api = process.env.RAFIQ_API ?? 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { proxy: { '/api': { target: api, changeOrigin: false } } },
  preview: { proxy: { '/api': { target: api, changeOrigin: false } } },
  build: {
    rollupOptions: { input: { main: 'index.html', demo: 'demo.html' } },
  },
  test: { environment: 'jsdom', setupFiles: './src/test/setup.ts' },
})
