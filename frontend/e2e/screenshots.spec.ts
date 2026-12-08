import { expect, test } from '@playwright/test'
import { join } from 'node:path'
import { createPlan, settle } from './helpers'

// Captures real screenshots of the running app for docs/screenshots. Only when asked: AETHER_SCREENSHOTS=1 npm run e2e -- screenshots
test.skip(!process.env.AETHER_SCREENSHOTS, 'set AETHER_SCREENSHOTS=1 to capture documentation screenshots')
const out = (name: string) => join(import.meta.dirname, '..', '..', 'docs', 'screenshots', `${name}.png`)

test('capture the demo flow', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  // Only the throw-away history is emptied, so the screenshots show just this flow.
  expect((await page.request.delete('/api/v1/history', { headers: { Origin: `http://localhost:${process.env.AETHER_E2E_UI_PORT ?? 5173}` } })).status()).toBe(204)
  const runId = await createPlan(page, 'Build a command-line calculator in Python that adds, subtracts, multiplies and divides two numbers.')
  await settle(page); await page.screenshot({ path: out('02-plan'), fullPage: true })
  await page.goto(`/approvals/${runId}`)
  await expect(page.getByRole('columnheader', { name: 'File that would be written' })).toBeVisible()
  await settle(page); await page.screenshot({ path: out('03-approval-checkpoint'), fullPage: true })
  await page.getByRole('button', { name: 'Approve and generate files' }).click()
  await expect(page.getByText(/The Developer generated \d+ files?\./)).toBeVisible({ timeout: 30_000 })
  await settle(page); await page.screenshot({ path: out('04-execution-completed'), fullPage: true })
  await page.goto(`/files/${runId}`)
  await expect(page.getByRole('tree', { name: 'Project files' })).toBeVisible()
  await expect(page.getByText('Generated code has not been run.')).toBeVisible()
  await settle(page); await page.screenshot({ path: out('05-files'), fullPage: true })
  await page.goto('/orchestrator/' + runId)
  await expect(page.getByRole('heading', { name: 'Orchestrator', level: 1 })).toBeVisible()
  await settle(page); await page.screenshot({ path: out('06-orchestrator'), fullPage: true })
  await page.goto('/history')
  await expect(page.getByRole('cell', { name: /calculator/ })).toBeVisible()
  await settle(page); await page.screenshot({ path: out('07-history'), fullPage: true })
  await page.goto('/')
  await expect(page.getByText('Current workflow', { exact: true })).toBeVisible()
  await settle(page); await page.screenshot({ path: out('01-dashboard'), fullPage: true })
})
