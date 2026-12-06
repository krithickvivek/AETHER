import { useSyncExternalStore } from 'react'

/**
 * The one source of truth for the theme. The user's choice (light, dark or system) is stored in localStorage under
 * `aether-theme`; the theme actually shown is written to <html data-theme>, which is what the CSS tokens key on.
 * index.html runs the same rules before first paint, so there is no flash of the wrong theme.
 */
export type ThemePreference = 'light' | 'dark' | 'system'
export type ResolvedTheme = 'light' | 'dark'

export const THEME_KEY = 'aether-theme'
export const THEME_OPTIONS: { value: ThemePreference; label: string }[] = [
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
  { value: 'system', label: 'System' },
]

const isPreference = (value: unknown): value is ThemePreference => value === 'light' || value === 'dark' || value === 'system'
const darkQuery = () => (typeof window !== 'undefined' && window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null)

export function readPreference(): ThemePreference {
  try {
    const stored = window.localStorage.getItem(THEME_KEY)
    return isPreference(stored) ? stored : 'system'
  } catch {
    return 'system' // storage blocked (private mode, policy): follow the system, keep working
  }
}

export function resolveTheme(preference: ThemePreference, systemPrefersDark: boolean): ResolvedTheme {
  return preference === 'system' ? (systemPrefersDark ? 'dark' : 'light') : preference
}

let preference: ThemePreference = 'system'
let resolved: ResolvedTheme = 'light'
let started = false
let watched: MediaQueryList | null = null
const onSystemChange = () => { if (preference === 'system') apply() }
const listeners = new Set<() => void>()

function apply() {
  resolved = resolveTheme(preference, darkQuery()?.matches ?? false)
  document.documentElement.setAttribute('data-theme', resolved)
  document.documentElement.style.colorScheme = resolved
  listeners.forEach((listener) => listener())
}

/** Read the stored choice, apply it, and follow operating-system and other-tab changes. Safe to call more than once. */
export function initTheme() {
  preference = readPreference()
  apply()
  watched?.removeEventListener('change', onSystemChange)
  watched = darkQuery()
  watched?.addEventListener('change', onSystemChange)
  if (started) return
  started = true
  window.addEventListener('storage', (event) => {
    if (event.key === THEME_KEY) { preference = readPreference(); apply() } // another tab changed it
  })
}

export function setThemePreference(next: ThemePreference) {
  preference = next
  try {
    window.localStorage.setItem(THEME_KEY, next)
  } catch {
    /* not persisted, but still applied for this session */
  }
  apply()
}

const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener) } }

export function useTheme() {
  const pref = useSyncExternalStore(subscribe, () => preference)
  const shown = useSyncExternalStore(subscribe, () => resolved)
  return { preference: pref, resolved: shown, setPreference: setThemePreference }
}
