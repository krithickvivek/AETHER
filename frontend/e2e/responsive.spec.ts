import { expect, test } from '@playwright/test'
import { createPlan, watch } from './helpers'

// Real rendering at phone and tablet widths: no page may scroll sideways, and the navigation must always be reachable (there is no menu button).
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

const LINKS = ['Dashboard', 'Orchestrator', 'Planning', 'Approvals', 'Execution', 'Files', 'History', 'Settings']
const WIDTHS = [1440, 1280, 1024, 820, 390]

// There is no hamburger or drawer at any width: the sidebar is permanent on desktop and becomes a row of tabs on narrow
// screens. Every link must be visible without opening anything, reach its page, and never blank or overflow the page.
for (const width of WIDTHS) {
  test(`no menu button; every navigation link works; nothing overflows (${width}px)`, async ({ page }) => {
    const problems = watch(page)
    await page.setViewportSize({ width, height: width < 600 ? 844 : 900 })
    await page.goto('/')
    await expect(page.getByRole('button', { name: /menu/i })).toHaveCount(0)
    const nav = page.getByRole('complementary', { name: 'Main navigation' })
    for (const name of LINKS) {
      await expect(nav.getByRole('link', { name })).toBeVisible()
      await nav.getByRole('link', { name }).click()
      await expect(page.getByRole('heading', { name: name === 'Dashboard' ? 'Your engineering workspace' : name, level: 1 })).toBeVisible()
      const sizes = await page.evaluate(() => ({
        over: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        text: document.body.innerText.trim().length,
        sidebar: document.querySelector('.sidebar')!.getBoundingClientRect().toJSON(),
        main: document.querySelector('.main')!.getBoundingClientRect().toJSON(),
      }))
      expect(sizes.over, `${name} overflows by ${sizes.over}px`).toBeLessThanOrEqual(0)
      expect(sizes.text).toBeGreaterThan(50) // never a blank page
      if (width > 980) expect(sizes.sidebar.right).toBeLessThanOrEqual(sizes.main.left + 1) // the sidebar never covers content
    }
    expect(problems).toEqual([])
  })
}
