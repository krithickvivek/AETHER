import { expect, type Page } from '@playwright/test'

export const CALCULATOR = 'Build a command-line calculator in Python that adds, subtracts, multiplies and divides two numbers.'

/** Collects everything a person would never want to see: console errors, failed requests, HTTP 5xx. */
export function watch(page: Page) {
  const problems: string[] = []
  page.on('console', (message) => {
    if (message.type() === 'error') problems.push(`console: ${message.text()}`)
  })
  page.on('pageerror', (error) => problems.push(`pageerror: ${error.message}`))
  page.on('requestfailed', (request) => {
    if (request.failure()?.errorText === 'net::ERR_ABORTED') return // the page cancelled a poll while navigating
    problems.push(`requestfailed: ${request.method()} ${request.url()} ${request.failure()?.errorText}`)
  })
  page.on('response', (response) => {
    if (response.status() >= 500) problems.push(`http ${response.status()}: ${response.request().method()} ${response.url()}`)
  })
  return problems
}

/** Create a plan through the real UI and wait until it is waiting for approval. Returns the run id. */
export async function createPlan(page: Page, requirement = CALCULATOR): Promise<string> {
  await page.goto('/planning')
  await page.getByLabel('What should be built?').fill(requirement)
  await page.getByRole('button', { name: 'Generate plan' }).click()
  await expect(page).toHaveURL(/\/planning\/[0-9a-f]+/)
  await expect(page.getByRole('link', { name: /Review and decide/ })).toBeVisible({ timeout: 30_000 })
  return page.url().match(/\/planning\/([0-9a-f]+)/)![1]
}

export const apiRun = async (page: Page, runId: string) => (await page.request.get(`/api/v1/runs/${runId}`)).json()

/** A write request shaped like the page's own (the API refuses POSTs that carry no allowed Origin). */
export const apiPost = (page: Page, path: string, data: unknown = {}) =>
  page.request.post(path, { data, headers: { Origin: `http://localhost:${process.env.AETHER_E2E_UI_PORT ?? 5173}` } })

/** Waits for the page-opening loader (the AETHER dot loader that shows for a moment on every page change) to be gone. */
export const settle = (page: Page) => expect(page.locator('.route-loader[data-show="true"]')).toHaveCount(0, { timeout: 5000 })
