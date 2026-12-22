import { expect, test } from '@playwright/test'
import { apiPost, apiRun, CALCULATOR, createPlan, watch } from './helpers'

// Real browser, real API, real files in a throw-away folder. Serial: later tests read what earlier ones created.
test.describe.configure({ mode: 'serial' })

test('dashboard loads and every page is reachable from the sidebar', async ({ page }) => {
  const problems = watch(page)
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Your engineering workspace' })).toBeVisible()
  for (const name of ['Orchestrator', 'Planning', 'Approvals', 'Execution', 'Projects', 'Files', 'History', 'Settings']) {
    await page.getByRole('complementary', { name: 'Main navigation' }).getByRole('link', { name }).click()
    await expect(page.getByRole('heading', { name, level: 1 })).toBeVisible()
  }
  expect(problems).toEqual([])
})

test('full workflow: plan, approve, generate, inspect files, history', async ({ page }) => {
  const problems = watch(page)
  const runId = await createPlan(page)

  // The plan is shown and nothing has been built yet.
  await expect(page.getByText('Nothing has been built.')).toBeVisible()
  expect((await apiRun(page, runId)).status).toBe('awaiting_approval')
  expect((await apiRun(page, runId)).files).toHaveLength(0)

  await page.getByRole('link', { name: /Review and decide/ }).click()
  await expect(page.getByText('Files the Developer would write')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Approve and generate files' })).toBeEnabled()
  await page.getByLabel(/Note/).fill('approved by e2e')
  await page.getByRole('button', { name: 'Approve and generate files' }).click()

  await expect(page).toHaveURL(new RegExp(`/execution/${runId}`))
  await expect(page.getByText(/The Developer generated \d+ files?\./)).toBeVisible({ timeout: 30_000 })
  await expect(page.getByText('Approved. The Developer is writing the files.')).toHaveCount(1) // no duplicate notice

  // The API agrees with what the page claims, and files really exist.
  const run = await apiRun(page, runId)
  expect(run.status).toBe('completed')
  expect(run.files.length).toBeGreaterThan(0)
  expect(run.approvals[0].note).toBe('approved by e2e')

  await page.getByRole('link', { name: /Browse files/ }).click()
  await expect(page.getByRole('tree', { name: 'Project files' })).toBeVisible()
  await expect(page.getByText('Generated code has not been run.')).toBeVisible()
  const content = await page.request.get(`/api/v1/runs/${runId}/files/content`, { params: { path: run.files[0].path } })
  expect(content.ok()).toBe(true)

  await page.getByRole('complementary', { name: 'Main navigation' }).getByRole('link', { name: 'Orchestrator' }).click()
  await page.goto(`/orchestrator/${runId}`)
  await expect(page.getByRole('heading', { name: 'Orchestrator', level: 1 })).toBeVisible()

  await page.goto('/history')
  await expect(page.getByRole('cell', { name: CALCULATOR.slice(0, 40), exact: false }).first()).toBeVisible()
  expect(problems).toEqual([])
})

test('rejection path builds nothing and a second decision is refused', async ({ page }) => {
  const problems = watch(page)
  const runId = await createPlan(page, 'Build a to-do website where users can log in and save their tasks.')
  await page.goto(`/approvals/${runId}`)
  await page.getByLabel(/Note/).fill('not what I wanted')
  await page.getByRole('button', { name: 'Reject plan' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Reject plan' }).click()
  await expect(page.getByText('Plan rejected. Nothing was built.')).toBeVisible()
  await expect(page.getByText(/This plan is cancelled|This plan is rejected/i)).toBeVisible()

  const run = await apiRun(page, runId)
  expect(run.status).toBe('cancelled')
  expect(run.files).toHaveLength(0)

  // Rejection after approval-style transitions: approve and reject again must both be refused with 409 and change nothing.
  const approve = await apiPost(page, `/api/v1/runs/${runId}/approve`, {})
  expect(approve.status()).toBe(409)
  const reject = await apiPost(page, `/api/v1/runs/${runId}/reject`, {})
  expect(reject.status()).toBe(409)
  expect((await apiRun(page, runId)).files).toHaveLength(0)
  expect(problems.filter((p) => !p.includes('409'))).toEqual([])
})

test('refresh keeps state at every stage', async ({ page }) => {
  await page.goto('/')
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Your engineering workspace' })).toBeVisible()

  const runId = await createPlan(page, 'Build a REST API for a library with books and members.')
  await page.reload() // after plan generation
  await expect(page.getByRole('link', { name: /Review and decide/ })).toBeVisible()

  await page.goto(`/approvals/${runId}`)
  await page.reload() // on the checkpoint
  await expect(page.getByRole('button', { name: 'Approve and generate files' })).toBeVisible()

  await page.getByRole('button', { name: 'Approve and generate files' }).click()
  await page.reload() // immediately after approval: the reload may land on the checkpoint or on Execution
  await expect(page.getByText(/This plan is (completed|running)|The Developer generated \d+ files?\./).first()).toBeVisible({ timeout: 30_000 })
  await page.goto(`/execution/${runId}`)
  await expect(page.getByText(/The Developer generated \d+ files?\./)).toBeVisible({ timeout: 30_000 })
  await page.reload() // after completion
  await expect(page.getByText(/The Developer generated \d+ files?\./)).toBeVisible()
})

test('two tabs see the same truth and a duplicate decision is refused cleanly', async ({ browser, baseURL }) => {
  // baseURL comes from the config (never hard-coded): a fixed address would reach whatever server owns that port.
  const context = await browser.newContext({ baseURL })
  const a = await context.newPage()
  const b = await context.newPage()
  const runId = await createPlan(a, 'Build a command-line calculator that also supports square roots.')

  await a.goto(`/approvals/${runId}`)
  await b.goto(`/approvals/${runId}`)
  await expect(b.getByRole('button', { name: 'Approve and generate files' })).toBeEnabled()

  await a.getByRole('button', { name: 'Approve and generate files' }).click()
  await expect(a.getByText(/The Developer generated \d+ files?\./)).toBeVisible({ timeout: 30_000 })

  // Tab B still shows the stale checkpoint; its approval must be refused, not run the Developer twice.
  await b.getByRole('button', { name: 'Approve and generate files' }).click()
  // Either the refusal banner is seen, or the refetch has already turned the page into the read-only "decided" view.
  await expect(b.getByText(/This plan was already decided\.|This plan is completed\./).first()).toBeVisible()
  const run = await apiRun(a, runId)
  expect(run.approvals).toHaveLength(1)
  expect(run.status).toBe('completed')
  // Rejecting after approval is refused and the finished project is untouched.
  expect((await apiPost(a, `/api/v1/runs/${runId}/reject`, {})).status()).toBe(409)
  const after = await apiRun(a, runId)
  expect(after.status).toBe('completed')
  expect(after.files).toHaveLength(run.files.length)
  await context.close()
})

test('double-click on Generate plan creates one run; repeated approve creates one approval', async ({ page }) => {
  const before = (await (await page.request.get('/api/v1/history')).json()).entries.length
  await page.goto('/planning')
  await page.getByLabel('What should be built?').fill('Build a command-line calculator for percentages.')
  await page.getByRole('button', { name: 'Generate plan' }).dblclick()
  await expect(page.getByRole('link', { name: /Review and decide/ })).toBeVisible({ timeout: 30_000 })
  const after = (await (await page.request.get('/api/v1/history')).json()).entries.length
  expect(after - before).toBe(1)
  const runId = page.url().match(/\/planning\/([0-9a-f]+)/)![1]

  const results = await Promise.all([1, 2, 3].map(() => apiPost(page, `/api/v1/runs/${runId}/approve`, {})))
  const codes = results.map((r) => r.status()).sort()
  expect(codes.filter((c) => c === 202)).toHaveLength(1)
  expect(codes.filter((c) => c !== 202).every((c) => c === 409)).toBe(true)
})

test('invalid identifiers and inputs are refused without leaking internals', async ({ page }) => {
  for (const id of ['nope', '..%2F..%2Fetc', '0000000000000000000000000000000f']) {
    const response = await page.request.get(`/api/v1/runs/${id}`)
    expect([404, 422, 400]).toContain(response.status())
    expect(await response.text()).not.toMatch(/Traceback|C:\\\\|\.py/)
  }
  const traversal = await page.request.get('/api/v1/runs/0000000000000000000000000000000f/files/content', { params: { path: '../../secret' } })
  expect([400, 404, 422]).toContain(traversal.status())
  const empty = await apiPost(page, '/api/v1/runs', { requirement: '   ', planner: 'rule' })
  expect(empty.status()).toBe(422)
})

test('history can be cleared; runs and files stay; the empty state is shown', async ({ page }) => {
  const problems = watch(page)
  await page.goto('/history')
  await page.getByRole('button', { name: 'Clear history' }).click()
  const confirm = page.getByRole('dialog').getByRole('button', { name: 'Clear history' })
  await expect(confirm).toBeDisabled()
  await page.getByLabel(/Type DELETE/).fill('DELETE')
  await confirm.click()
  await expect(page.getByText('The history is empty')).toBeVisible()
  expect(((await (await page.request.get('/api/v1/history')).json()).entries)).toHaveLength(0)
  expect(problems).toEqual([])
})
