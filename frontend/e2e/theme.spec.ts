import { expect, test, type Page } from '@playwright/test'
import { apiRun, createPlan, watch } from './helpers'

test.describe.configure({ mode: 'serial' })

const bg = (page: Page) => page.evaluate(() => getComputedStyle(document.body).backgroundColor)
const themeOf = (page: Page) => page.evaluate(() => document.documentElement.getAttribute('data-theme'))

/** In the page: the contrast of every visible piece of text against the colour it is really drawn on. */
async function textContrast(page: Page) {
  return page.evaluate(() => {
    const parse = (c: string) => (c.match(/[\d.]+/g) ?? []).map(Number) as [number, number, number, number?]
    const lum = ([r, g, b]: number[]) => {
      const f = (v: number) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
      return 0.2126 * f(r!) + 0.7152 * f(g!) + 0.0722 * f(b!)
    }
    const backdrop = (el: Element): number[] => {
      for (let node: Element | null = el; node; node = node.parentElement) {
        const [r, g, b, a = 1] = parse(getComputedStyle(node).backgroundColor)
        if (a === 1) return [r, g, b]
        if (a > 0) { // blend a translucent layer over what is behind it
          const under = node.parentElement ? backdrop(node.parentElement) : [255, 255, 255]
          return [r, g, b].map((v, i) => v * a + under[i]! * (1 - a))
        }
      }
      return [255, 255, 255]
    }
    const failures: string[] = []
    let checked = 0
    for (const el of document.querySelectorAll('#root *')) {
      const own = [...el.childNodes].filter((n) => n.nodeType === 3 && n.textContent?.trim()).map((n) => n.textContent!.trim()).join(' ')
      if (!own) continue
      const style = getComputedStyle(el)
      const box = el.getBoundingClientRect()
      if (style.visibility === 'hidden' || style.display === 'none' || box.width === 0 || box.height === 0 || Number(style.opacity) < 1) continue
      if ((el as HTMLButtonElement).disabled || el.closest('[disabled],[aria-disabled="true"]')) continue // disabled text is exempt in WCAG
      const [r, g, b] = parse(style.color)
      const back = backdrop(el)
      const l1 = lum([r!, g!, b!]), l2 = lum(back)
      const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)
      checked++
      const large = parseFloat(style.fontSize) >= 24 || (parseFloat(style.fontSize) >= 18.66 && Number(style.fontWeight) >= 700)
      if (ratio < (large ? 3 : 4.5)) failures.push(`${ratio.toFixed(2)} "${own.slice(0, 40)}" <${el.tagName.toLowerCase()} class="${el.className}"> ${style.color} on rgb(${back.map(Math.round)})`)
    }
    return { checked, failures }
  })
}

let waitingRun = ''

test('seed: one plan rejected, one completed, one waiting', async ({ page }) => {
  test.setTimeout(180_000)
  const rejected = await createPlan(page, 'Build a todo list command-line app with add, list and done commands.')
  await page.goto(`/approvals/${rejected}`)
  await page.getByRole('button', { name: 'Reject plan' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Reject plan' }).click()
  await expect.poll(async () => (await apiRun(page, rejected)).status).toBe('cancelled')
  const done = await createPlan(page)
  await page.goto(`/approvals/${done}`)
  await page.getByRole('button', { name: 'Approve and generate files' }).click()
  await expect.poll(async () => (await apiRun(page, done)).status, { timeout: 90_000 }).toBe('completed')
  waitingRun = await createPlan(page)
})

test.describe('theme selection', () => {
  test('System follows the operating system and reacts while the app is open', async ({ page }) => {
    await page.emulateMedia({ colorScheme: 'dark' })
    await page.goto('/', { waitUntil: 'domcontentloaded' })
    expect(await themeOf(page), 'set by the inline script before the app has rendered').toBe('dark')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    expect(await bg(page)).toBe('rgb(12, 12, 13)')
    await page.emulateMedia({ colorScheme: 'light' })
    await expect.poll(() => themeOf(page)).toBe('light')
    expect(await bg(page)).not.toBe('rgb(12, 12, 13)')
  })

  test('an explicit choice overrides the system, survives a reload and applies without one', async ({ page }) => {
    const problems = watch(page)
    await page.emulateMedia({ colorScheme: 'light' })
    await page.goto('/settings')
    const group = page.getByRole('group', { name: 'Theme' })
    await group.getByRole('button', { name: 'Dark' }).click()
    expect(await themeOf(page)).toBe('dark') // immediately, no reload
    expect(await bg(page)).toBe('rgb(12, 12, 13)')
    await page.reload({ waitUntil: 'domcontentloaded' })
    expect(await themeOf(page)).toBe('dark')
    await expect(group.getByRole('button', { name: 'Dark' })).toHaveAttribute('aria-pressed', 'true')
    await page.emulateMedia({ colorScheme: 'dark' })
    await group.getByRole('button', { name: 'Light' }).click()
    expect(await themeOf(page)).toBe('light')
    await page.reload({ waitUntil: 'domcontentloaded' })
    expect(await themeOf(page)).toBe('light')
    await group.getByRole('button', { name: 'System' }).click()
    expect(await themeOf(page)).toBe('dark') // the (emulated) system is dark
    expect(problems).toEqual([])
  })

  test('switching theme keeps the page and its state', async ({ page }) => {
    await page.emulateMedia({ colorScheme: 'light' })
    await page.goto('/planning')
    await page.getByLabel('What should be built?').fill('Something I have typed but not submitted.')
    await page.evaluate(() => localStorage.setItem('aether-theme', 'dark'))
    await page.evaluate(() => window.dispatchEvent(new StorageEvent('storage', { key: 'aether-theme' })))
    await expect.poll(() => themeOf(page)).toBe('dark')
    await expect(page.getByLabel('What should be built?')).toHaveValue('Something I have typed but not submitted.')
  })
})

const PAGES = (): [string, string][] => [
  ['dashboard', '/'], ['orchestrator', `/orchestrator/${waitingRun}`], ['planning', `/planning/${waitingRun}`], ['approvals', `/approvals/${waitingRun}`],
  ['execution', '/execution'], ['projects', '/projects'], ['files', '/files'], ['history', '/history'], ['settings', '/settings'],
]

for (const theme of ['light', 'dark'] as const) {
  test.describe(`rendered contrast, ${theme} theme`, () => {
    for (const name of ['dashboard', 'orchestrator', 'planning', 'approvals', 'execution', 'projects', 'files', 'history', 'settings']) {
      test(`${name}: every visible text is readable against its real background`, async ({ page }) => {
        const problems = watch(page)
        await page.addInitScript((value) => localStorage.setItem('aether-theme', value), theme)
        const path = PAGES().find(([n]) => n === name)![1]
        await page.goto(path)
        await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
        await page.waitForTimeout(450) // the page-in animation settles
        expect(await themeOf(page)).toBe(theme)
        const { checked, failures } = await textContrast(page)
        expect(checked).toBeGreaterThan(8)
        expect(failures, failures.join('\n')).toEqual([])
        expect(problems).toEqual([])
      })
    }
  })
}

test('every status word on the pages is visible text in both themes (colour is never the only signal)', async ({ page }) => {
  for (const theme of ['light', 'dark']) {
    await page.addInitScript((value) => localStorage.setItem('aether-theme', value), theme)
    for (const path of ['/', '/history']) {
      await page.goto(path)
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
      await expect(page.locator('.status').first()).toBeVisible()   // the lists load after the heading appears: wait for them, then read all (the check below is unchanged)
      const statuses = await page.locator('.status').evaluateAll((els) => els.map((e) => (e.textContent ?? '').trim()))
      expect(statuses.length).toBeGreaterThan(0)
      for (const text of statuses) expect(text.length, `an empty status on ${path}`).toBeGreaterThan(0)
    }
  }
})
