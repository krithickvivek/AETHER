import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import indexHtml from '../../index.html?raw'
import { THEME_KEY, initTheme, readPreference, resolveTheme, setThemePreference, useTheme } from './theme'

/** A controllable stand-in for the operating system's colour-scheme setting. */
function mockSystem(initialDark: boolean) {
  let dark = initialDark
  const listeners = new Set<() => void>()
  window.matchMedia = vi.fn().mockImplementation(() => ({
    get matches() { return dark },
    addEventListener: (_: string, cb: () => void) => listeners.add(cb),
    removeEventListener: (_: string, cb: () => void) => listeners.delete(cb),
  })) as unknown as typeof window.matchMedia
  return { set(next: boolean) { dark = next; listeners.forEach((cb) => cb()) } }
}
const shown = () => document.documentElement.getAttribute('data-theme')

beforeEach(() => {
  window.localStorage.clear()
  document.documentElement.removeAttribute('data-theme')
})

describe('theme rules', () => {
  it('resolves explicit choices regardless of the system, and system by the system', () => {
    expect(resolveTheme('light', true)).toBe('light')
    expect(resolveTheme('dark', false)).toBe('dark')
    expect(resolveTheme('system', true)).toBe('dark')
    expect(resolveTheme('system', false)).toBe('light')
  })

  it('treats a missing or invalid stored value as System', () => {
    expect(readPreference()).toBe('system')
    window.localStorage.setItem(THEME_KEY, 'purple')
    expect(readPreference()).toBe('system')
  })
})

describe('theme behaviour', () => {
  it('Light shows light even when the system is dark', () => {
    mockSystem(true)
    setThemePreference('light'); initTheme()
    expect(shown()).toBe('light')
  })

  it('Dark shows dark even when the system is light', () => {
    mockSystem(false)
    setThemePreference('dark'); initTheme()
    expect(shown()).toBe('dark')
  })

  it('System follows the operating system, including changes while the app is open', () => {
    const system = mockSystem(false)
    setThemePreference('system'); initTheme()
    expect(shown()).toBe('light')
    act(() => system.set(true))
    expect(shown()).toBe('dark')
    act(() => system.set(false))
    expect(shown()).toBe('light')
  })

  it('an explicit preference overrides later system changes', () => {
    const system = mockSystem(false)
    setThemePreference('light'); initTheme()
    act(() => system.set(true))
    expect(shown()).toBe('light')
  })

  it('persists the choice and restores it after a reload', () => {
    mockSystem(false)
    setThemePreference('dark')
    expect(window.localStorage.getItem(THEME_KEY)).toBe('dark')
    document.documentElement.removeAttribute('data-theme') // a fresh page
    initTheme()
    expect(shown()).toBe('dark')
    expect(readPreference()).toBe('dark')
  })

  it('switching theme updates subscribers immediately without touching other state', () => {
    mockSystem(false)
    setThemePreference('light'); initTheme()
    const { result } = renderHook(() => useTheme())
    expect(result.current.preference).toBe('light')
    act(() => result.current.setPreference('dark'))
    expect(result.current.preference).toBe('dark')
    expect(result.current.resolved).toBe('dark')
    expect(document.documentElement.style.colorScheme).toBe('dark')
  })

  it('still works when storage is blocked', () => {
    mockSystem(true)
    const spy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked') })
    expect(() => setThemePreference('light')).not.toThrow()
    expect(shown()).toBe('light')
    spy.mockRestore()
  })
})

describe('the pre-paint script in index.html agrees with the app', () => {
  const script = /<script>([\s\S]*?)<\/script>/.exec(indexHtml)?.[1] ?? ''
  const run = (stored: string | null, systemDark: boolean) => {
    mockSystem(systemDark)
    document.documentElement.removeAttribute('data-theme')
    if (stored) window.localStorage.setItem(THEME_KEY, stored)
    new Function(script)()
    return shown()
  }
  it('exists', () => expect(script.length).toBeGreaterThan(50))
  for (const stored of ['light', 'dark', 'system', null, 'junk'] as const) {
    for (const systemDark of [false, true]) {
      it(`stored=${String(stored)} system=${systemDark ? 'dark' : 'light'} gives the same theme as theme.ts`, () => {
        const expected = resolveTheme(stored === 'light' || stored === 'dark' ? stored : 'system', systemDark)
        expect(run(stored, systemDark)).toBe(expected)
      })
    }
  }
})
