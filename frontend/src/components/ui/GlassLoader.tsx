import { useEffect, useRef } from 'react'
import { mountGlassLoader } from '../../lib/glassLoader'

/**
 * The AETHER loading picture, used wherever something loads: a small pill with a blinking coral dot, the name of what is
 * loading, a soft coral light from above and a row of dots with a bright head. `card` puts it on a floating white card.
 */
export function GlassLoader({ label, pill = 'Loading', card = false, announce = true, size = 'md' }: { label?: string; pill?: string; card?: boolean; announce?: boolean; size?: 'md' | 'lg' }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  useEffect(() => (canvas.current ? mountGlassLoader(canvas.current) : undefined), [])
  const a11y = announce ? { role: 'status', 'aria-label': label ?? pill } : { 'aria-hidden': true }
  return (
    <div className={`loader loader-${size}${card ? ' loader-card' : ''}`} {...a11y}>
      <canvas ref={canvas} className="loader-canvas" aria-hidden="true" />
      <span className="loader-pill"><i className="loader-dot" />{pill}</span>
      {label && label !== pill ? <span className="loader-name">{label}</span> : null}
    </div>
  )
}
