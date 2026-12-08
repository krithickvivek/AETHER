import { useEffect, useRef } from 'react'
import { digitsAt, drawBar, drawNumber, readColours } from '../../lib/dotMatrix'

/**
 * The loading picture for work the agents are doing (planning, approval, generation): a small pill with a blinking dot,
 * what is happening now, a dot-matrix percentage that rolls like an odometer, a bar of dots and a count of steps.
 * It is minimal on purpose: no light effects. `percent` is a real figure from the job's own progress, never invented.
 */
export function AgentLoader({ title, detail, percent, done, total, unit = 'steps' }: { title: string; detail?: string; percent: number; done: number; total: number; unit?: string }) {
  const num = useRef<HTMLCanvasElement>(null)
  const bar = useRef<HTMLCanvasElement>(null)
  const target = useRef(percent)
  useEffect(() => { target.current = percent }, [percent])
  useEffect(() => {
    const n = num.current, b = bar.current
    if (!n || !b || typeof requestAnimationFrame !== 'function') return undefined
    const col = readColours()
    const reduced = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches
    let shown = reduced ? target.current : 0
    let raf = 0, last = performance.now()
    const tick = (now: number) => {
      const dt = Math.min(0.05, (now - last) / 1000); last = now
      shown += (target.current - shown) * (1 - Math.exp(-dt * 3.2))   // eases towards the real figure
      drawNumber(n, digitsAt(shown), 8, now / 1000, col)
      drawBar(b, shown / 100, col)
      if (!reduced) raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [])
  return (
    <div className="agent-loader" role="status" aria-label={`${title}: ${Math.round(percent)} percent`}>
      <span className="loader-pill"><i className="loader-dot" />{title}</span>
      {detail ? <span className="agent-loader-detail">{detail}</span> : null}
      <canvas ref={num} className="agent-loader-num" aria-hidden="true" />
      <canvas ref={bar} className="agent-loader-bar" aria-hidden="true" />
      <span className="agent-loader-foot">{done} / {total} {unit}</span>
    </div>
  )
}
