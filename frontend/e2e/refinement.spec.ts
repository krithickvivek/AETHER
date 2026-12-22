import { expect, test, type Page } from '@playwright/test'
import { createPlan, watch } from './helpers'

// Visual-refinement checks on the real rendered pages: surface hierarchy, no overlap or overflow at four widths, keyboard focus.
test.describe.configure({ mode: 'serial' })

const PAGES = ['/', '/orchestrator', '/planning', '/approvals', '/execution', '/files', '/history', '/settings']
const THEMES = ['light', 'dark'] as const
let waiting = ''

const useTheme = (page: Page, theme: string) => page.addInitScript((value) => localStorage.setItem('aether-theme', value), theme)
const colour = (page: Page, selector: string, prop = 'backgroundColor') =>
  page.locator(selector).first().evaluate((el, p) => getComputedStyle(el)[p as 'color'], prop)

test('seed: a plan that waits for a decision', async ({ page }) => {
  test.setTimeout(120_000)
  waiting = await createPlan(page)
})

for (const theme of THEMES) {
  test(`surface hierarchy is visible, ${theme}: page, sidebar and cards are three different surfaces`, async ({ page }) => {
    await useTheme(page, theme)
    await page.goto('/settings')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    const body = await colour(page, 'body')
    const sidebar = await colour(page, '.sidebar')
    const card = await colour(page, '.panel')
    expect(new Set([body, sidebar, card]).size, `${body} / ${sidebar} / ${card}`).toBe(3)
    expect(await page.locator('.panel').first().evaluate((el) => getComputedStyle(el).borderTopWidth)).toBe('1px')
    // a recessed input well sits visibly apart from the card it is in
    await page.goto('/planning')
    const well = await colour(page, 'textarea')
    expect(well).not.toBe(await colour(page, '.panel'))
  })

  test(`the dashboard has no overlapping regions and no sideways overflow, ${theme}`, async ({ page }) => {
    await useTheme(page, theme)
    await page.setViewportSize({ width: 1440, height: 1200 })
    await page.goto('/')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    const boxes = await page.evaluate(() => {
      const rect = (el: Element) => { const r = el.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom } }
      const panels = [...document.querySelectorAll('.console > .panel, .console > .stack > .panel')].map(rect)
      const rows = [...document.querySelectorAll('.console .list-row')].map((row) => ({ row: rect(row), panel: rect(row.closest('.panel')!) }))
      return { panels, rows }
    })
    for (const [i, a] of boxes.panels.entries()) for (const b of boxes.panels.slice(i + 1)) {
      const overlap = a.l < b.r && b.l < a.r && a.t < b.b && b.t < a.b
      expect(overlap, 'two dashboard cards overlap').toBe(false)
    }
    for (const { row, panel } of boxes.rows) { // separators and hover meet the card edge exactly; nothing pokes outside the card
      expect(row.l).toBeGreaterThanOrEqual(panel.l - 1)
      expect(row.r).toBeLessThanOrEqual(panel.r + 1)
    }
  })
}

for (const theme of THEMES) for (const width of [1440, 1280, 820, 390]) {
  test(`no overflow, no overlapping status labels, ${theme} at ${width}px`, async ({ page }) => {
    const problems = watch(page)
    await useTheme(page, theme)
    await page.setViewportSize({ width, height: 900 })
    for (const path of PAGES) {
      await page.goto(path === '/approvals' ? `/approvals/${waiting}` : path)
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
      await page.waitForTimeout(300)
      const result = await page.evaluate(() => {
        const overflow = document.documentElement.scrollWidth - document.documentElement.clientWidth
        const clash: string[] = []
        for (const row of document.querySelectorAll('.list-row, .agent-row, .health-row, .tl-head')) {
          const parts = [...row.children].filter((c) => (c.textContent ?? '').trim()).map((c) => ({ c, r: c.getBoundingClientRect() }))
          for (const [i, a] of parts.entries()) for (const b of parts.slice(i + 1)) {
            const w = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left)
            const h = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top)
            if (w > 1 && h > 1) clash.push(`${(a.c.textContent ?? '').trim().slice(0, 25)} / ${(b.c.textContent ?? '').trim().slice(0, 25)}`)
          }
        }
        const cut = [...document.querySelectorAll('.status')].filter((s) => s.scrollWidth > s.clientWidth + 1 && !s.querySelector('.status-label')).length
        return { overflow, clash, cut }
      })
      expect(result.overflow, `${path} overflows by ${result.overflow}px`).toBeLessThanOrEqual(0)
      expect(result.clash, `${path}: overlapping content`).toEqual([])
      expect(result.cut, `${path}: a status label is cut off`).toBe(0)
    }
    expect(problems).toEqual([])
  })
}

for (const theme of THEMES) {
  test(`keyboard: every Tab stop shows a visible focus ring, ${theme}`, async ({ page }) => {
    await useTheme(page, theme)
    await page.goto('/')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    const seen = new Set<string>()
    for (let i = 0; i < 24; i++) {
      await page.keyboard.press('Tab')
      const ring = await page.evaluate(() => {
        const el = document.activeElement as HTMLElement | null
        if (!el || el === document.body) return null
        const s = getComputedStyle(el)
        return { id: `${el.tagName}:${(el.textContent ?? '').trim().slice(0, 24)}`, width: parseFloat(s.outlineWidth), style: s.outlineStyle, colour: s.outlineColor, shadow: s.boxShadow }
      })
      if (!ring) continue
      seen.add(ring.id)
      const visible = (ring.style !== 'none' && ring.width >= 2) || ring.shadow !== 'none'
      expect(visible, `no visible focus on ${ring.id} (${ring.style} ${ring.width}px)`).toBe(true)
    }
    expect(seen.size).toBeGreaterThan(8)
  })

  test(`keyboard: the theme control works without a mouse, ${theme}`, async ({ page }) => {
    await useTheme(page, theme)
    await page.goto('/settings')
    const group = page.getByRole('group', { name: 'Theme' })
    await group.getByRole('button', { name: 'Light' }).focus()
    await page.keyboard.press('Tab')
    await page.keyboard.press('Enter') // Dark
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    await group.getByRole('button', { name: 'Light' }).focus()
    await page.keyboard.press('Enter')
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
    await expect(group.getByRole('button', { name: 'Light' })).toHaveAttribute('aria-pressed', 'true')
  })
}

test('a plan that is waiting for a decision is visibly distinct from a decided one', async ({ page }) => {
  await useTheme(page, 'dark')
  await page.goto(`/approvals/${waiting}`)
  await expect(page.getByText('Awaiting your decision').first()).toBeVisible()
  const panel = page.locator('.panel-decision')
  await expect(panel).toHaveCount(1)
  await expect(panel.getByRole('button', { name: /Approve/ })).toBeVisible()
  const border = await panel.evaluate((el) => getComputedStyle(el).borderTopColor)
  const plain = await page.locator('.panel:not(.panel-decision)').first().evaluate((el) => getComputedStyle(el).borderTopColor)
  expect(border).not.toBe(plain)
})
