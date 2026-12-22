import { Monitor, Moon, Sun } from 'lucide-react'
import { useTheme, type ThemePreference } from '../../lib/theme'

const NEXT: Record<ThemePreference, ThemePreference> = { light: 'dark', dark: 'system', system: 'light' }
const LABEL: Record<ThemePreference, string> = { light: 'Light', dark: 'Dark', system: 'System' }

/** A compact header control that steps Light, Dark, System. The full three-way choice with explanations is in Settings. */
export function ThemeToggle() {
  const { preference, setPreference } = useTheme()
  const Icon = preference === 'light' ? Sun : preference === 'dark' ? Moon : Monitor
  return (
    <button
      type="button"
      className="btn btn-ghost btn-icon btn-sm theme-toggle"
      onClick={() => setPreference(NEXT[preference])}
      title={`Theme: ${LABEL[preference]}. Click for ${LABEL[NEXT[preference]]}.`}
      aria-label={`Theme: ${LABEL[preference]}. Switch to ${LABEL[NEXT[preference]]}.`}
    >
      <Icon size={16} aria-hidden="true" />
    </button>
  )
}
