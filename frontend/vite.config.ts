/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The browser only ever talks to the Vite server (same origin). Vite forwards /api to the local AETHER API.
// changeOrigin makes the API see its own Host header; the browser's Origin (http://localhost:5173) is accepted by the
// API only when it was started with `python -m aether_api --dev`.
const apiTarget = process.env.AETHER_API_TARGET ?? 'http://127.0.0.1:8765'
const port = Number(process.env.AETHER_UI_PORT ?? 5173)

export default defineConfig({
  plugins: [react()],
  server: {
    host: 'localhost',
    port,
    strictPort: true,
    proxy: { '/api': { target: apiTarget, changeOrigin: true } },
  },
  preview: { host: 'localhost', port, strictPort: true, proxy: { '/api': { target: apiTarget, changeOrigin: true } } },
  build: { sourcemap: false, chunkSizeWarningLimit: 600 },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    globals: true,
    testTimeout: 15000, // jsdom on a busy Windows machine; the default 5 s made correct page tests flaky
    css: { include: [/\.css/] },
    restoreMocks: true,
    exclude: ['e2e/**', 'node_modules/**', 'dist/**'], // Playwright specs run with npm run e2e
  },
})
