import { expect, test } from '@playwright/test'
import { createPlan, watch } from './helpers'

// Real rendering at phone and tablet widths: no page may scroll sideways, and the menu button must open the navigation.
const PAGES = ['/', '/orchestrator', '/planning', '/approvals', '/execution', '/files', '/history', '/settings']

for (const [name, size] of [['phone', { width: 390, height: 844 }], ['tablet', { width: 820, height: 1180 }]] as const) {
  test(`no horizontal overflow on any page (${name})`, async ({ page }) => {
    const problems = watch(page)
    await page.setViewportSize(size)
    await createPlan(page, `Build a to-do website where users can log in (${name}).`)
    for (const path of PAGES) {
      await page.goto(path)
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
      expect(overflow, `${path} overflows by ${overflow}px`).toBeLessThanOrEqual(0)
    }
    expect(problems).toEqual([])
  })
}

test('phone: menu button opens navigation', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  await page.getByRole('button', { name: 'Open menu' }).click()
  await page.getByRole('complementary', { name: 'Main navigation' }).getByRole('link', { name: 'History' }).click()
  await expect(page.getByRole('heading', { name: 'History', level: 1 })).toBeVisible()
})
