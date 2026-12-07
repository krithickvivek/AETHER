import { describe, expect, it } from 'vitest'
import tokensCss from './tokens.css?raw'

/**
 * WCAG 2.2 contrast of the colour pairs the interface really renders, computed from the values in tokens.css.
 * A new or changed token that breaks a pair fails here, so contrast cannot drift unnoticed.
 */
type Tokens = ((name: string) => string) & { has: (name: string) => boolean }

function theme(selector: RegExp): Tokens {
  const block = tokensCss.match(new RegExp(`${selector.source}\\s*\\{([^}]*)\\}`))?.[1] ?? ''
  const map = new Map([...block.matchAll(/(--[a-z0-9-]+):\s*(#[0-9a-fA-F]{6})/g)].map((m) => [m[1] ?? '', m[2] ?? '']))
  return Object.assign((name: string) => map.get(name) ?? 'MISSING', { has: (name: string) => map.has(name) })
}
const LIGHT = theme(/:root,\s*:root\[data-theme='light'\]/)
const DARK = theme(/:root\[data-theme='dark'\]/)

const channel = (v: number) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
function rgb(hex: string): [number, number, number] {
  if (!/^#[0-9a-f]{6}$/i.test(hex)) throw new Error(`not a colour: ${hex}`)
  const n = parseInt(hex.slice(1), 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}
const lum = (hex: string) => {
  const [r, g, b] = rgb(hex)
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
}
const ratio = (a: string, b: string) => {
  const x = lum(a), y = lum(b)
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05)
}
function hsl(hex: string): { h: number; s: number; l: number } {
  const [r, g, b] = rgb(hex).map((v) => v / 255) as [number, number, number]
  const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min
  const l = (max + min) / 2
  if (d === 0) return { h: -1, s: 0, l: l * 100 }
  const h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4
  return { h: (h * 60 + 360) % 360, s: (d / (1 - Math.abs(2 * l - 1))) * 100, l: l * 100 }
}
const hue = (hex: string) => hsl(hex).h

const STATUSES = ['success', 'warning', 'error', 'info', 'neutral', 'running']
const SURFACES = ['--color-background', '--color-sidebar', '--color-surface', '--color-surface-secondary', '--color-surface-elevated']
const TOKENS = [...SURFACES, '--color-border', '--color-border-subtle', '--color-border-control', '--color-text-primary', '--color-text-secondary', '--color-text-muted', '--color-text-disabled', '--color-text-inverse', '--color-accent', '--color-accent-hover', '--color-accent-active', '--color-accent-subtle', '--color-accent-border', '--color-accent-text', '--color-focus', '--color-highlight', '--color-nav-hover', '--color-nav-active', '--color-btn-secondary', '--color-btn-secondary-hover']

for (const [name, t] of [['light', LIGHT], ['dark', DARK]] as const) {
  describe(`${name} theme contrast`, () => {
    it('defines every token', () => {
      for (const key of TOKENS) expect(t.has(key), key).toBe(true)
      for (const s of STATUSES) for (const part of ['text', 'bg', 'border', 'indicator']) expect(t.has(`--status-${s}-${part}`), `${s}-${part}`).toBe(true)
    })

    it('text is at least 4.5:1 on every surface it appears on (primary, secondary, muted)', () => {
      for (const surface of SURFACES) for (const text of ['--color-text-primary', '--color-text-secondary', '--color-text-muted']) {
        expect(ratio(t(text), t(surface)), `${text} on ${surface}`).toBeGreaterThanOrEqual(4.5)
      }
    })

    it('accent text, focus ring and inverse text on accent are readable', () => {
      for (const surface of ['--color-background', '--color-surface', '--color-surface-secondary']) {
        expect(ratio(t('--color-accent-text'), t(surface)), `accent-text on ${surface}`).toBeGreaterThanOrEqual(4.5)
        expect(ratio(t('--color-focus'), t(surface)), `focus on ${surface}`).toBeGreaterThanOrEqual(3)
      }
      for (const state of ['--color-accent', '--color-accent-hover', '--color-accent-active']) {
        expect(ratio(t('--color-text-inverse'), t(state)), `inverse text on ${state}`).toBeGreaterThanOrEqual(4.5)
      }
      expect(ratio(t('--color-accent-text'), t('--color-accent-subtle'))).toBeGreaterThanOrEqual(4.5)
    })

    it('navigation and secondary-button states keep their text readable', () => {
      for (const fill of ['--color-nav-hover', '--color-nav-active', '--color-btn-secondary', '--color-btn-secondary-hover']) {
        for (const text of ['--color-text-primary', '--color-text-secondary']) expect(ratio(t(text), t(fill)), `${text} on ${fill}`).toBeGreaterThanOrEqual(4.5)
      }
      expect(ratio(t('--color-accent-text'), t('--color-nav-active'))).toBeGreaterThanOrEqual(4.5)
    })

    it('the metal highlight is visible (3:1) on the sidebar and the page; it is decorative, never text', () => {
      for (const surface of ['--color-sidebar', '--color-background']) expect(ratio(t('--color-highlight'), t(surface)), `highlight on ${surface}`).toBeGreaterThanOrEqual(3)
    })

    it('control borders are at least 3:1 against the surface they sit on', () => {
      for (const surface of ['--color-background', '--color-surface']) {
        expect(ratio(t('--color-border-control'), t(surface)), `control border on ${surface}`).toBeGreaterThanOrEqual(3)
      }
    })

    it('disabled text is visibly weaker than active text', () => {
      expect(ratio(t('--color-text-disabled'), t('--color-background'))).toBeLessThan(ratio(t('--color-text-muted'), t('--color-background')))
    })

    for (const s of STATUSES) {
      it(`status ${s}: label readable on its tint, the page and surfaces; indicator visible`, () => {
        expect(ratio(t(`--status-${s}-text`), t(`--status-${s}-bg`)), `${s} text on its tint`).toBeGreaterThanOrEqual(4.5)
        for (const surface of ['--color-background', '--color-surface', '--color-surface-secondary']) {
          expect(ratio(t(`--status-${s}-text`), t(surface)), `${s} text on ${surface}`).toBeGreaterThanOrEqual(4.5)
          expect(ratio(t(`--status-${s}-indicator`), t(surface)), `${s} indicator on ${surface}`).toBeGreaterThanOrEqual(3)
        }
        expect(ratio(t(`--status-${s}-indicator`), t(`--status-${s}-bg`)), `${s} indicator on its tint`).toBeGreaterThanOrEqual(3)
      })
    }
  })
}

describe('semantic identity is the same in both themes', () => {
  const RANGES: Record<string, [number, number]> = { success: [120, 165], warning: [30, 52], info: [205, 225], running: [205, 225] }
  for (const [s, [lo, hi]] of Object.entries(RANGES) as [string, [number, number]][]) {
    it(`${s} indicator and text keep their hue (${lo}-${hi} degrees) in light and dark`, () => {
      for (const t of [LIGHT, DARK]) for (const part of ['text', 'indicator']) {
        const h = hue(t(`--status-${s}-${part}`))
        expect(h >= lo && h <= hi, `${s}-${part} hue ${h.toFixed(0)}`).toBe(true)
      }
    })
  }
  it('error stays red (hue within 350-360 or 0-10) in light and dark', () => {
    for (const t of [LIGHT, DARK]) for (const part of ['text', 'indicator']) {
      const h = hue(t(`--status-error-${part}`))
      expect(h >= 350 || h <= 10, `error-${part} hue ${h.toFixed(0)}`).toBe(true)
    }
  })
  it('neutral stays a quiet grey (saturation at most 20%)', () => {
    for (const t of [LIGHT, DARK]) expect(hsl(t('--status-neutral-indicator')).s).toBeLessThanOrEqual(20)
  })
})

describe('the two palettes: Midnight Teal (dark) and Porcelain and Sage (light)', () => {
  it('dark surfaces are blue-green midnight (hue 170-205), restrained (saturation <= 60%), and never pure black', () => {
    for (const k of SURFACES) {
      const c = hsl(DARK(k))
      expect(c.h >= 170 && c.h <= 205, `${k} hue ${c.h.toFixed(0)}`).toBe(true)
      expect(c.s, `${k} saturation`).toBeLessThanOrEqual(60)
      expect(c.l, `${k} lightness`).toBeGreaterThan(3)
      expect(c.l, `${k} lightness`).toBeLessThan(28)
    }
  })
  it('dark surfaces step up in lightness: sidebar < page < card < raised < overlay', () => {
    const order = ['--color-sidebar', '--color-background', '--color-surface', '--color-surface-secondary', '--color-surface-elevated']
    const values = order.map((k) => lum(DARK(k)))
    expect([...values].sort((a, b) => a - b)).toEqual(values)
  })
  it('light surfaces are porcelain and sage (hue 120-175, channel spread <= 16 so they stay pale) and never pure white', () => {
    for (const k of SURFACES) {
      const c = hsl(LIGHT(k))
      expect(c.h >= 120 && c.h <= 175, `${k} hue ${c.h.toFixed(0)}`).toBe(true)
      const ch = rgb(LIGHT(k))
      expect(Math.max(...ch) - Math.min(...ch), `${k} channel spread`).toBeLessThanOrEqual(16)
      expect(LIGHT(k).toLowerCase(), k).not.toBe('#ffffff')
    }
  })
  it('the accent is teal in both themes, a different hue family from success green, and the highlight is a warm metal', () => {
    for (const t of [LIGHT, DARK]) {
      const a = hue(t('--color-accent')), s = hue(t('--status-success-indicator')), m = hue(t('--color-highlight'))
      expect(a >= 160 && a <= 190, `accent hue ${a.toFixed(0)}`).toBe(true)
      expect(Math.abs(a - s), 'accent vs success').toBeGreaterThanOrEqual(15)
      expect(m >= 30 && m <= 55, `highlight hue ${m.toFixed(0)}`).toBe(true)
    }
  })
  it('light and dark are distinct experiences: every surface differs and light is the lighter theme', () => {
    for (const k of SURFACES) {
      expect(LIGHT(k)).not.toBe(DARK(k))
      expect(lum(LIGHT(k)), k).toBeGreaterThan(lum(DARK(k)))
    }
  })
})
