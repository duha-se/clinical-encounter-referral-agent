import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // The existing tests exercise the offline preview; the API tests render <App mode="api" client={...} /> themselves.
  test: { environment: 'jsdom', setupFiles: './src/test/setup.ts', env: { VITE_USE_DEMO: '1' } },
})
