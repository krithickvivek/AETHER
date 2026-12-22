import { expect, test, type Page } from '@playwright/test'
import { apiRun, watch } from './helpers'

// Mission 2 workflow in a real browser against a fake Ollama (no model is loaded or downloaded).
// Run with `npm run e2e:isolated`. Tagged so the default run (which has no fake Ollama) skips it.
test.describe.configure({ mode: 'serial' })

const FAKE = `http://127.0.0.1:${process.env.AETHER_E2E_OLLAMA_PORT ?? 11555}`
const EXPENSES = 'Build an expense tracker in Python with a core module, a command-line entry point and unit tests.'
const CALCULATOR = 'Build a command-line calculator in Python that adds, subtracts, multiplies and divides two numbers.'

const setMode = async (page: Page, mode: string) => { await page.request.post(`${FAKE}/__mode`, { data: { mode } }) }
const stats = async (page: Page) => (await page.request.get(`${FAKE}/__stats`)).json() as Promise<{ chat: number; files: number; architecture: number }>

async function plan(page: Page, requirement: string, method: 'template' | 'generated') {
  await page.goto('/planning')
  await page.getByLabel('What should be built?').fill(requirement)
  if (method === 'generated') await page.getByRole('button', { name: /Design and generate with local AI/ }).click()
  await page.getByRole('button', { name: 'Generate plan' }).click()
  await expect(page).toHaveURL(/\/planning\/[0-9a-f]+/)
  await expect(page.getByRole('link', { name: /Review and decide/ })).toBeVisible({ timeout: 60_000 })
  return page.url().match(/\/planning\/([0-9a-f]+)/)![1]
}

test.beforeEach(async ({ page }) => { await setMode(page, 'ok') })

test('@fake-ollama the tested template is the default and never calls the model', async ({ page }) => {
  const problems = watch(page)
  await page.goto('/planning')
  await expect(page.getByRole('button', { name: /Tested template \(default\)/ })).toHaveAttribute('aria-pressed', 'true')
  const runId = await plan(page, CALCULATOR, 'template')
  expect((await apiRun(page, runId)).architecture).toBeNull()
  expect((await stats(page)).chat).toBe(0)
  expect(problems).toEqual([])
})

test('@fake-ollama architecture is shown for review and nothing is written before approval', async ({ page }) => {
  const problems = watch(page)
  const runId = await plan(page, EXPENSES, 'generated')
  const run = await apiRun(page, runId)
  expect(run.architecture.source).toMatch(/^ollama:/) // designed by the (fake) model, not the rule-based fallback
  expect(run.files).toHaveLength(0)
  await page.getByRole('link', { name: /Review and decide/ }).click()
  await expect(page.getByText('app/core.py').first()).toBeVisible()
  await expect(page.getByRole('button', { name: 'Generate with local AI' })).toHaveAttribute('aria-pressed', 'true')
  expect((await stats(page)).files).toBe(0) // the architecture was designed, no file was requested
  expect(problems).toEqual([])
})

test('@fake-ollama approve, generate, validate and review the files', async ({ page }) => {
  const problems = watch(page)
  const runId = await plan(page, EXPENSES, 'generated')
  await page.goto(`/approvals/${runId}`)
  await page.getByRole('button', { name: 'Approve and generate with AI' }).click()
  await expect(page).toHaveURL(new RegExp(`/execution/${runId}`))
  await expect(page.getByText(/The Developer generated 6 files\./)).toBeVisible({ timeout: 90_000 })
  await expect(page.getByText('Passed').first()).toBeVisible()
  const run = await apiRun(page, runId)
  expect(run.status).toBe('completed')
  expect(run.project_type).toBe('generated')
  expect(run.files.map((f: { path: string }) => f.path).sort()).toContain('README.md')
  expect(problems).toEqual([])
})

test('@fake-ollama rejecting a generated plan builds nothing and asks the model for no code', async ({ page }) => {
  const runId = await plan(page, EXPENSES, 'generated')
  await page.goto(`/approvals/${runId}`)
  await page.getByRole('button', { name: 'Reject plan' }).click()
  await page.getByRole('button', { name: /Reject/ }).last().click()
  await expect.poll(async () => (await apiRun(page, runId)).status).toBe('cancelled')
  expect((await apiRun(page, runId)).files).toHaveLength(0)
  expect((await stats(page)).files).toBe(0)
})

test('@fake-ollama files that fail validation fall back to the tested template and say so', async ({ page }) => {
  const problems = watch(page)
  const runId = await plan(page, CALCULATOR, 'generated')
  await setMode(page, 'broken_syntax')
  await page.goto(`/approvals/${runId}`)
  await page.getByRole('button', { name: 'Generate with local AI' }).click() // a template fits, so it is the default choice
  await page.getByRole('button', { name: 'Approve and generate with AI' }).click()
  await expect(page.getByText('Generation failed, so a tested template was built instead.')).toBeVisible({ timeout: 120_000 })
  const run = await apiRun(page, runId)
  expect(run.status).toBe('completed')
  expect(run.files.map((f: { path: string }) => f.path)).toContain('calculator.py')
  expect(run.generation.fell_back_to_template).toBe(true)
  expect(problems).toEqual([])
})

test('@fake-ollama a model that is not available is explained and planning still works', async ({ page }) => {
  await setMode(page, 'down')
  // The API remembers model readiness for a few seconds; wait until it reports the change before looking at the page.
  await expect.poll(async () => (await (await page.request.get('/api/v1/models')).json()).code_ready, { timeout: 30_000 }).toBe(false)
  await page.goto('/planning')
  await page.getByRole('button', { name: /Design and generate with local AI/ }).click() // the code-model notice belongs to this choice
  await expect(page.getByText('The code model is not ready.')).toBeVisible()
  const runId = await plan(page, EXPENSES, 'generated')
  expect((await apiRun(page, runId)).architecture.source).toBe('rule-based')
  await page.goto('/settings')
  await expect(page.getByText('Code model not ready')).toBeVisible()
})

test('@fake-ollama settings list both roles and the candidate model is not the default', async ({ page }) => {
  await page.goto('/settings')
  await expect(page.getByText('candidate (not default)')).toBeVisible()
  await expect(page.getByText('qwen2.5-coder:3b').first()).toBeVisible()
  // no 7b model is registered. Scoped to the model table: the page also prints the API's random hex instance id, which contains "7b" by chance about 4% of the time.
  await expect(page.getByRole('table', { name: 'Registered models' }).getByText(/7b/i)).toHaveCount(0)
})
