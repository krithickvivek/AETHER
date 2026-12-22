import { expect, test, type Page } from '@playwright/test'
import { createHash } from 'node:crypto'
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, relative } from 'node:path'
import { watch } from './helpers'

// The Stop button, end to end: a real browser, a real AETHER API with the code model switched on, a real project folder, and a fake Ollama whose
// generation never finishes on its own (mode "hold": it sends a first fragment and then waits for the CLIENT to hang up).
// Nothing here sleeps for a fixed time: every wait is a poll on something observable (the fake model's own counters, the run record, the page).
// What is proven: the cancel request reaches the backend, the HTTP request to the model is really closed (provider cancellation: the model server saw the
// disconnect), the page shows "cancelled", nothing was applied, tested or promoted, the original folder is byte-identical, and the next run works.
// Isolated mode only (`npm run e2e:isolated`): it needs the generation-enabled API on its own ports (see playwright.config.ts).
test.describe.configure({ mode: 'serial' })

const FAKE = `http://127.0.0.1:${process.env.AETHER_E2E_OLLAMA_PORT ?? 11555}`
const UI = `http://localhost:${process.env.AETHER_E2E_GEN_UI_PORT ?? 15174}`
const REQUEST = 'Fix the bug: apply_discount returns amounts that are not rounded to cents (19.99 with 15% should give 16.99)'

const FILES: Record<string, string> = {
  'shop/__init__.py': '',
  'shop/pricing.py': 'def apply_discount(total, percent):\n    """Reduce a total by a percentage (0-100)."""\n    return total - total * percent / 100\n',
  'tests/__init__.py': '',
  'tests/test_pricing.py': 'import unittest\n\nfrom shop.pricing import apply_discount\n\n\nclass PricingTests(unittest.TestCase):\n    def test_discount_takes_a_percentage_off(self):\n        self.assertEqual(apply_discount(200, 25), 150)\n',
  'requirements.txt': '# no third-party packages\n',
}

let folder = ''
let projectId = ''
const treeHash = (root: string) => {
  const digest = createHash('sha256')
  const walk = (dir: string): string[] => readdirSync(dir).flatMap((name) => {
    const full = join(dir, name)
    return statSync(full).isDirectory() ? walk(full) : [full]
  })
  for (const file of walk(root).sort()) digest.update(relative(root, file).replaceAll('\\', '/') + '\0').update(readFileSync(file)).update('\0')
  return digest.digest('hex')
}
let originalHash = ''

const origin = { Origin: UI }
const get = async (page: Page, path: string) => (await page.request.get(`${UI}${path}`)).json()
const post = (page: Page, path: string, data: unknown = {}) => page.request.post(`${UI}${path}`, { data, headers: origin })
const fakeMode = (page: Page, mode: string) => page.request.post(`${FAKE}/__mode`, { data: { mode } })
const fakeStats = async (page: Page) => (await page.request.get(`${FAKE}/__stats`)).json() as Promise<{ started: number; inflight: number; aborted: number; chat: number }>

test.beforeAll(() => {
  folder = mkdtempSync(join(tmpdir(), 'aether-e2e-cancel-'))
  for (const [name, text] of Object.entries(FILES)) {
    const target = join(folder, ...name.split('/'))
    mkdirSync(dirname(target), { recursive: true })
    writeFileSync(target, text)
  }
  originalHash = treeHash(folder)
})
test.afterAll(() => { if (folder) rmSync(folder, { recursive: true, force: true }) })

/** Start a run through the real Planning page and approve it through the real Approvals page. Returns the run id. */
async function startAndApprove(page: Page): Promise<string> {
  await page.goto(`${UI}/planning`)
  await page.getByLabel('What should be built?').fill(REQUEST)
  await page.getByRole('button', { name: 'Generate plan' }).click()
  const choice = page.getByRole('button', { name: /Continue “/ })   // the page asks which project when it cannot tell
  const review = page.getByRole('link', { name: /Review and decide/ })
  await expect(choice.or(review).first()).toBeVisible({ timeout: 30_000 })
  if (await choice.count()) await choice.first().click()
  await expect(review).toBeVisible({ timeout: 30_000 })
  const runId = page.url().match(/\/planning\/([0-9a-f]+)/)![1]
  await review.click()
  await expect(page.getByRole('button', { name: 'Approve and change a copy' })).toBeEnabled()
  await page.getByRole('button', { name: 'Approve and change a copy' }).click()
  return runId
}

test('@fake-ollama Stop cuts off a long generation: the model request is closed, nothing is applied, the folder is untouched', async ({ page }) => {
  const problems = watch(page)
  const preview = await (await post(page, '/api/v1/projects/import/preview', { path: folder })).json()
  const accepted = await (await post(page, '/api/v1/projects/import', { path: folder, preview_token: preview.preview_token })).json()
  projectId = accepted.project_id
  expect(projectId).toBeTruthy()

  await fakeMode(page, 'hold')   // resets the fake model's counters
  const runId = await startAndApprove(page)
  expect(await fakeStats(page)).toMatchObject({ started: 0 })   // planning and approval never called the model

  // The generation is genuinely in flight: the fake model has an open request that it will never finish by itself.
  await expect.poll(async () => (await fakeStats(page)).inflight, { timeout: 30_000 }).toBe(1)
  expect((await get(page, `/api/v1/runs/${runId}`)).active_job).toBeTruthy()   // the run has a live job: that is what shows the Stop button

  await page.goto(`${UI}/orchestrator/${runId}`)
  const panel = page.getByLabel('Engineering change')
  const stop = panel.getByRole('group', { name: 'Stop this run' }).getByRole('button')
  await expect(stop).toBeEnabled()
  await stop.click()

  // 1. The backend received the cancellation, and 2. the provider really hung up: the model server saw the client disconnect.
  await expect.poll(async () => (await fakeStats(page)).aborted, { timeout: 20_000 }).toBe(1)
  expect((await fakeStats(page)).inflight).toBe(0)
  await expect.poll(async () => (await get(page, `/api/v1/runs/${runId}`)).status, { timeout: 20_000 }).toBe('cancelled')
  const run = await get(page, `/api/v1/runs/${runId}`)
  expect(JSON.stringify(run.events ?? run.messages)).toMatch(/Cancelled by the user|cancelled by the user/)
  expect(run.files).toHaveLength(0)

  // 3. The page says so, and the Stop button is gone (the run is no longer live).
  await expect(panel.getByText('Cancelled: nothing was changed')).toBeVisible()
  await expect(panel.getByRole('group', { name: 'Stop this run' })).toHaveCount(0)

  // 4. The engineering record: cancelled, no edit applied, no test run, nothing promotable.
  const view = await get(page, `/api/v1/runs/${runId}/engineering`)
  expect(view.phase).toBe('cancelled')
  expect(view.implementation).toBe('cancelled')
  expect(view.changes).toEqual([])
  expect(view.diff).toBe('')
  expect(view.tests.executed).toBe(false)
  expect(view.promotion.allowed).toBe(false)
  expect(view.promotion.state).toBe('not_requested')
  expect(view.attempts.map((a: { outcome: string }) => a.outcome)).toContain('cancelled')
  expect((await fakeStats(page)).chat).toBe(1)   // exactly the one model call; no retry or correction was started after the Stop

  // A promotion cannot be forced, and the project workspace was never created.
  const forced = await post(page, `/api/v1/runs/${runId}/engineering/promotion`, { decision: 'approve', acknowledge_unverified: true })
  expect(forced.ok()).toBe(false)
  expect((await get(page, `/api/v1/runs/${runId}/engineering`)).promotion.state).toBe('not_requested')

  // 5. The original project folder is byte-identical.
  expect(treeHash(folder)).toBe(originalHash)
  expect(readFileSync(join(folder, 'shop/pricing.py'), 'utf8')).toBe(FILES['shop/pricing.py'])

  // 6. Cleanup: nothing is left running, so a second Stop is refused honestly and the model server holds no open request.
  const again = await post(page, `/api/v1/runs/${runId}/cancel`)
  expect(again.status()).toBe(409)
  expect((await fakeStats(page)).inflight).toBe(0)
  expect(problems.filter((p) => !p.includes('409'))).toEqual([])
})

test('@fake-ollama after a Stop the next run starts normally, is tested, and still needs the person\'s approval to promote', async ({ page }) => {
  const problems = watch(page)
  await fakeMode(page, 'edit')
  const runId = await startAndApprove(page)
  await expect.poll(async () => (await get(page, `/api/v1/runs/${runId}`)).status, { timeout: 90_000 }).toBe('completed')

  const view = await get(page, `/api/v1/runs/${runId}/engineering`)
  expect(view.implementation).toBe('complete')
  expect(view.changes.map((c: { path: string }) => c.path)).toEqual(['shop/pricing.py'])
  expect(view.tests.state).toBe('passed')
  expect(view.tests.executed).toBe(true)
  expect(view.promotion.allowed).toBe(true)
  expect(view.promotion.state).toBe('not_requested')   // finishing is not an approval
  expect(view.attempts.map((a: { outcome: string }) => a.outcome)).not.toContain('cancelled')
  expect((await fakeStats(page)).aborted).toBe(0)

  await page.goto(`${UI}/orchestrator/${runId}`)
  await expect(page.getByLabel('Engineering change').getByText('Changed, reviewed and tested')).toBeVisible()
  expect(treeHash(folder)).toBe(originalHash)   // the copy was changed, the original folder was not
  expect(problems).toEqual([])
})
