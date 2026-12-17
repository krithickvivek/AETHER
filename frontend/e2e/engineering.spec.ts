import { expect, test } from '@playwright/test'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { apiPost, apiRun, watch } from './helpers'

// Real browser, real API, real files: an imported project is changed on an isolated copy, shown as a diff, and promoted only on the person's decision.
// The server runs the restricted local process runner (AETHER_ENGINEERING_TESTS=restricted-process): the project's own tests really execute, on the unchanged
// snapshot and on the copy. A second project with no tests shows the other honest path: "Not run", and promotion only with an explicit acknowledgement.
test.describe.configure({ mode: 'serial' })

const FILES: Record<string, string> = {
  'pyproject.toml': '[project]\nname = "inventory-service"\n',
  'inventory.py': 'def add_item(item, items=[]):\n    items.append(item)\n    return items\n\n\ndef parse_count(text):\n    try:\n        return int(text)\n    except:\n        return 0\n',
  'cli.py': 'from inventory import parse_count\n\n\ndef main():\n    return parse_count("3")\n',
  'tests/test_inventory.py': 'import unittest\nfrom inventory import parse_count\n\n\nclass T(unittest.TestCase):\n    def test_count(self):\n        self.assertEqual(parse_count("5"), 5)\n',
}
let folder = ''
test.beforeAll(() => {
  folder = mkdtempSync(join(tmpdir(), 'aether-e2e-engineering-'))
  for (const [name, text] of Object.entries(FILES)) {
    const target = join(folder, ...name.split('/'))
    mkdirSync(dirname(target), { recursive: true })
    writeFileSync(target, text)
  }
})
test.afterAll(() => { if (folder) rmSync(folder, { recursive: true, force: true }) })

test('plan, approve, see the tests really pass, promote on approval, and roll back', async ({ page }) => {
  const problems = watch(page)
  const preview = await (await apiPost(page, '/api/v1/projects/import/preview', { path: folder })).json()
  const accepted = await (await apiPost(page, '/api/v1/projects/import', { path: folder, preview_token: preview.preview_token })).json()
  const projectId: string = accepted.project_id
  const created = await (await apiPost(page, '/api/v1/runs', { requirement: 'Fix the bare except clauses and the mutable default arguments', planner: 'rule', project_id: projectId })).json()
  const runId: string = created.run_id
  await expect.poll(async () => (await apiRun(page, runId)).status, { timeout: 30_000 }).toBe('awaiting_approval')

  await page.goto(`/approvals/${runId}`)
  const panel = page.getByLabel('Engineering change')
  await expect(panel.getByText('This is a plan.')).toBeVisible()
  await expect(panel.getByText('inventory.py').first()).toBeVisible()
  await expect(panel.getByLabel('Diff')).toContainText('+    except Exception:')
  expect((await apiRun(page, runId)).files).toHaveLength(0)
  await page.getByRole('button', { name: 'Approve and change a copy' }).click()

  await expect.poll(async () => (await apiRun(page, runId)).status, { timeout: 60_000 }).toBe('completed')
  await page.goto(`/orchestrator/${runId}`)
  const done = page.getByLabel('Engineering change')
  await expect(done.getByLabel('Implemented, tested, reviewed, promoted')).toBeVisible()
  await expect(done.getByText('Changed, reviewed and tested')).toBeVisible()
  await expect(done.getByText(/Ran in a restricted local process \(not container isolation\)/)).toBeVisible()
  await expect(done.getByText(/executed tests passed/)).toBeVisible()
  await done.getByText('Test output').click()
  await expect(done.getByText(/test_count/)).toBeVisible()
  const tested = await (await page.request.get(`/api/v1/runs/${runId}/engineering`)).json()
  expect(tested.tests.state).toBe('passed')
  expect(tested.tests.executed).toBe(true)
  expect(tested.promotion.needs_acknowledgement).toBe(false)
  expect(readFileSync(join(folder, 'inventory.py'), 'utf8')).toBe(FILES['inventory.py'])   // the original folder was not touched

  await expect(done.getByRole('checkbox')).toHaveCount(0)   // real passing tests: nothing to acknowledge
  await done.getByRole('button', { name: 'Approve promotion' }).click()
  await expect(done.getByText('Promoted to the project workspace.')).toBeVisible()
  const view = await (await page.request.get(`/api/v1/runs/${runId}/engineering`)).json()
  expect(view.promotion.state).toBe('approved')
  expect(view.promotion.acknowledged_unverified).toBe(false)

  await done.getByRole('button', { name: /Roll back this promotion/ }).click()
  await expect(done.getByText('This promotion was rolled back.')).toBeVisible()
  expect(readFileSync(join(folder, 'inventory.py'), 'utf8')).toBe(FILES['inventory.py'])

  // The same execution is in the project's rooms and in the Studio.
  const feed = await (await page.request.get(`/api/v1/projects/${projectId}/conversation`)).json()
  const senders = new Set(feed.items.filter((i: { run_id: string }) => i.run_id === runId).map((i: { sender: string }) => i.sender))
  for (const name of ['Developer', 'Reviewer', 'Tester']) expect(senders.has(name)).toBe(true)
  await page.goto(`/studio/${runId}`)
  await expect(page.getByRole('group', { name: 'Execution graph' })).toBeVisible()
  await expect(page.getByRole('button', { name: /Developer/ }).first()).toBeVisible()
  expect(problems).toEqual([])
})

test('a project with no tests is shown as "Not run" and is promoted only with an explicit acknowledgement', async ({ page }) => {
  const untested = mkdtempSync(join(tmpdir(), 'aether-e2e-untested-'))
  try {
    writeFileSync(join(untested, 'pyproject.toml'), '[project]\nname = "no-tests"\n')
    writeFileSync(join(untested, 'reader.py'), FILES['inventory.py'])
    const preview = await (await apiPost(page, '/api/v1/projects/import/preview', { path: untested })).json()
    const accepted = await (await apiPost(page, '/api/v1/projects/import', { path: untested, preview_token: preview.preview_token })).json()
    const created = await (await apiPost(page, '/api/v1/runs', { requirement: 'Fix the bare except clauses', planner: 'rule', project_id: accepted.project_id })).json()
    const runId: string = created.run_id
    await expect.poll(async () => (await apiRun(page, runId)).status, { timeout: 30_000 }).toBe('awaiting_approval')
    await page.goto(`/approvals/${runId}`)
    await page.getByRole('button', { name: 'Approve and change a copy' }).click()
    await expect.poll(async () => (await apiRun(page, runId)).status, { timeout: 60_000 }).toBe('completed')
    await page.goto(`/orchestrator/${runId}`)
    const done = page.getByLabel('Engineering change')
    await expect(done.getByText(/Not run\./)).toBeVisible()   // the page must not claim that untested work passed
    const approve = done.getByRole('button', { name: 'Approve promotion' })
    await expect(approve).toBeDisabled()
    await done.getByRole('checkbox').check()
    await approve.click()
    await expect(done.getByText('Promoted to the project workspace.')).toBeVisible()
    const view = await (await page.request.get(`/api/v1/runs/${runId}/engineering`)).json()
    expect(view.promotion.acknowledged_unverified).toBe(true)
    expect(readFileSync(join(untested, 'reader.py'), 'utf8')).toBe(FILES['inventory.py'])
  } finally {
    rmSync(untested, { recursive: true, force: true })
  }
})
