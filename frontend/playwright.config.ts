import { defineConfig } from '@playwright/test'
import { join } from 'node:path'
import { tmpdir } from 'node:os'

// Real-browser tests: a real AETHER API and the real Vite server, no mocked responses.
// All data goes to a throw-away folder under the system temp directory, never to ~/AETHER-projects or .aether/.
// Ports are the documented defaults (the API only accepts the Vite origin localhost:5173 in --dev mode).
// reuseExistingServer is false on purpose: if your own dev servers are running, the test refuses to start
// instead of writing into your real data. Stop them first.
export const DATA_DIR = join(tmpdir(), 'aether-e2e-data')
const repoRoot = join(import.meta.dirname, '..')

export default defineConfig({
  testDir: './e2e',
  outputDir: './e2e/.results',
  timeout: 60_000,
  expect: { timeout: 10_000 },
  workers: 1, // the tests share one API and one data folder
  fullyParallel: false,
  retries: 0,
  reporter: [['list']],
  use: {
    baseURL: 'http://localhost:5173',
    channel: 'chrome', // the installed Chrome; no browser download
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  globalSetup: './e2e/global-setup.ts',
  webServer: [
    {
      command: 'python -m aether_api --dev',
      cwd: repoRoot,
      url: 'http://127.0.0.1:8765/api/v1/health',
      reuseExistingServer: false,
      timeout: 60_000,
      env: {
        AETHER_RUNS_DIR: join(DATA_DIR, 'runs'),
        AETHER_HISTORY_FILE: join(DATA_DIR, 'history.json'),
        AETHER_PLANNER: 'rule',
      },
    },
    {
      command: 'npm run dev',
      url: 'http://localhost:5173',
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
})
