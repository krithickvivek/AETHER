import { defineConfig } from '@playwright/test'
import { join } from 'node:path'
import { tmpdir } from 'node:os'

// Real-browser tests: a real AETHER API and a real web server, no mocked responses.
// All data goes to a throw-away folder under the system temp directory, never to ~/AETHER-projects or .aether/.
// reuseExistingServer is false on purpose: if a port is already in use the run refuses to start instead of
// attaching to (and writing into) somebody's real servers.
//
// Two modes:
//   default                 the documented ports (API 8765, Vite 5173): stop your own dev servers first.
//   AETHER_E2E_ISOLATED=1   `npm run e2e:isolated`: other ports (API 18765, UI 15173, fake Ollama 11555), a one-off
//                           production build served by `vite preview` (no second dev server, so your running Vite and its
//                           dependency cache are not touched), and a fake Ollama that stands in for the model.
const isolated = process.env.AETHER_E2E_ISOLATED === '1'
const apiPort = Number(process.env.AETHER_E2E_API_PORT ?? (isolated ? 18765 : 8765))
const uiPort = Number(process.env.AETHER_E2E_UI_PORT ?? (isolated ? 15173 : 5173))
const ollamaPort = Number(process.env.AETHER_E2E_OLLAMA_PORT ?? 11555)
process.env.AETHER_E2E_UI_PORT = String(uiPort) // read by e2e/helpers.ts
process.env.AETHER_E2E_OLLAMA_PORT = String(ollamaPort)
// The Stop-button spec needs the code model switched on (AETHER_GENERATION=ollama), which would change the planning of the other specs, so it
// gets its own API, its own data folder and its own preview server (isolated mode only).
const genApiPort = Number(process.env.AETHER_E2E_GEN_API_PORT ?? 18766)
const genUiPort = Number(process.env.AETHER_E2E_GEN_UI_PORT ?? 15174)
process.env.AETHER_E2E_GEN_UI_PORT = String(genUiPort)
if (isolated && [8765, 5173, 11434].some((p) => [apiPort, uiPort, ollamaPort].includes(p))) {
  throw new Error('Isolated mode must not use 8765, 5173 or 11434: those belong to your own servers.')
}

export const DATA_DIR = join(tmpdir(), 'aether-e2e-data')
const GEN_DATA_DIR = join(tmpdir(), 'aether-e2e-data-gen')
const DIST_DIR = join(tmpdir(), 'aether-e2e-dist')
const repoRoot = join(import.meta.dirname, '..')

const api = {
  command: `python -m aether_api --dev --port ${apiPort} --dev-port ${uiPort}`,
  cwd: repoRoot,
  url: `http://127.0.0.1:${apiPort}/api/v1/health`,
  reuseExistingServer: false,
  timeout: 60_000,
  env: {
    AETHER_RUNS_DIR: join(DATA_DIR, 'runs'),
    AETHER_HISTORY_FILE: join(DATA_DIR, 'history.json'),
    AETHER_PLANNER: 'rule',
    // The engineering tests really execute the imported project's own tests, in the restricted local process runner (not container isolation).
    AETHER_ENGINEERING_TESTS: 'restricted-process',
    ...(isolated ? { AETHER_OLLAMA_URL: `http://127.0.0.1:${ollamaPort}`, AETHER_SKIP_RAM_CHECK: '1' } : {}),
  },
}

const genApi = {
  command: `python -m aether_api --dev --port ${genApiPort} --dev-port ${genUiPort}`,
  cwd: repoRoot,
  url: `http://127.0.0.1:${genApiPort}/api/v1/health`,
  reuseExistingServer: false,
  timeout: 60_000,
  env: {
    AETHER_RUNS_DIR: join(GEN_DATA_DIR, 'runs'),
    AETHER_HISTORY_FILE: join(GEN_DATA_DIR, 'history.json'),
    AETHER_PLANNER: 'rule',
    AETHER_GENERATION: 'ollama',
    AETHER_ENGINEERING_TESTS: 'restricted-process',
    AETHER_OLLAMA_URL: `http://127.0.0.1:${ollamaPort}`,
    AETHER_SKIP_RAM_CHECK: '1',
  },
}

export default defineConfig({
  testDir: './e2e',
  outputDir: './e2e/.results',
  timeout: 60_000,
  expect: { timeout: 10_000 },
  workers: 1, // the tests share one API and one data folder
  fullyParallel: false,
  retries: 0,
  reporter: [['list']],
  // The generation specs need the fake Ollama; the original specs need none.
  grep: isolated ? undefined : /^(?!.*@fake-ollama)/,
  use: {
    baseURL: `http://localhost:${uiPort}`,
    channel: 'chrome', // the installed Chrome; no browser download
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  globalSetup: './e2e/global-setup.ts',
  webServer: isolated
    ? [
        { command: `node e2e/fake-ollama.mjs ${ollamaPort}`, url: `http://127.0.0.1:${ollamaPort}/__stats`, reuseExistingServer: false, timeout: 30_000 },
        api,
        genApi,
        {
          command: `npx vite build --outDir "${DIST_DIR}" --emptyOutDir && npx vite preview --outDir "${DIST_DIR}"`,
          url: `http://localhost:${uiPort}`,
          reuseExistingServer: false,
          timeout: 240_000,
          env: { AETHER_UI_PORT: String(uiPort), AETHER_API_TARGET: `http://127.0.0.1:${apiPort}` },
        },
        {
          // A second preview of the same build, pointed at the generation-enabled API. The build above has finished by now (servers start in order).
          command: `npx vite preview --bypass-lock --outDir "${DIST_DIR}"`,   // Vite allows one preview lock per project; this is a deliberate second one
          url: `http://localhost:${genUiPort}`,
          reuseExistingServer: false,
          timeout: 60_000,
          env: { AETHER_UI_PORT: String(genUiPort), AETHER_API_TARGET: `http://127.0.0.1:${genApiPort}` },
        },
      ]
    : [
        api,
        { command: 'npm run dev', url: `http://localhost:${uiPort}`, reuseExistingServer: false, timeout: 60_000 },
      ],
})
