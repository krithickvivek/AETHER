import { expect, test, type Page } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { apiRun } from './helpers'

// Documentation screenshots of the redesigned interface, taken from real runs (built by the fake Ollama in the throw-away
// data folder, so the pages show genuine API data). Only when asked: AETHER_SCREENSHOTS=1 npm run e2e:isolated -- redesign-shots
test.skip(!process.env.AETHER_SCREENSHOTS, 'set AETHER_SCREENSHOTS=1 to capture documentation screenshots')
test.describe.configure({ mode: 'serial' })

const FAKE = `http://127.0.0.1:${process.env.AETHER_E2E_OLLAMA_PORT ?? 11555}`
const OUT = join(import.meta.dirname, '..', '..', 'docs', 'screenshots', 'themes')
const EXPENSES = 'Build an expense tracker in Python with a core module, a command-line entry point and unit tests.'
const CALCULATOR = 'Build a command-line calculator in Python that adds, subtracts, multiplies and divides two numbers.'
const setMode = (page: Page, mode: string) => page.request.post(`${FAKE}/__mode`, { data: { mode } })

async function plan(page: Page, requirement: string, generated: boolean) {
  await page.goto('/planning')
  await page.getByLabel('What should be built?').fill(requirement)
  if (generated) await page.getByRole('button', { name: /Design and generate with local AI/ }).click()
  await page.getByRole('button', { name: 'Generate plan' }).click()
  await expect(page.getByRole('link', { name: /Review and decide/ })).toBeVisible({ timeout: 60_000 })
  return page.url().match(/\/planning\/([0-9a-f]+)/)![1]
}

let doneRun = ''
let pendingRun = ''

test('seed real runs: one completed, one failed, one waiting', async ({ page }) => {
  test.setTimeout(240_000)
  mkdirSync(OUT, { recursive: true })
  await page.request.delete('/api/v1/history', { headers: { Origin: `http://localhost:${process.env.AETHER_E2E_UI_PORT}` } })
  await setMode(page, 'ok')
  doneRun = await plan(page, EXPENSES, true)
  await page.goto(`/approvals/${doneRun}`)
  await page.getByRole('button', { name: 'Approve and generate with AI' }).click()
  await expect(page.getByText(/The Developer generated 6 files\./)).toBeVisible({ timeout: 90_000 })
  await setMode(page, 'broken_syntax')
  const failed = await plan(page, 'Build a chess engine with an opening book and a command-line board.', true)
  await page.goto(`/approvals/${failed}`)
  await page.getByRole('button', { name: 'Approve and generate with AI' }).click()
  await expect.poll(async () => (await apiRun(page, failed)).status, { timeout: 120_000 }).toBe('failed')
  await setMode(page, 'ok')
  pendingRun = await plan(page, CALCULATOR, false)
})

const PAGES = (): [string, string][] => [
  ['dashboard', '/'], ['orchestrator', `/orchestrator/${doneRun}`], ['planning', '/planning'], ['approvals', `/approvals/${pendingRun}`],
  ['execution', `/execution/${doneRun}`], ['files', `/files/${doneRun}`], ['history', '/history'], ['settings', '/settings'],
]

for (const theme of ['light', 'dark'] as const) {
  for (const [width, height] of [[1440, 900], [1280, 800], [820, 1180], [390, 844]] as const) {
    test(`${theme} screenshots at ${width}px`, async ({ page }) => {
      await page.addInitScript((value) => localStorage.setItem('aether-theme', value), theme)
      await page.setViewportSize({ width, height: width === 1440 ? 1500 : height })
      for (const [name, path] of width === 1440 ? PAGES() : PAGES().slice(0, 1)) {
        await page.goto(path)
        await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
        await page.waitForTimeout(500)
        await page.screenshot({ path: join(OUT, `${theme}-${name}-${width}.png`), fullPage: width !== 1440 || name === 'dashboard' })
      }
      if (width === 390 || width === 820) {
        for (const [name, path] of [['approvals', '/approvals/' + pendingRun], ['settings', '/settings']] as const) {
          await page.goto(path)
          await page.waitForTimeout(500)
          await page.screenshot({ path: join(OUT, `${theme}-${name}-${width}.png`), fullPage: true })
        }
      }
    })
  }
}
