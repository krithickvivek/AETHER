/**
 * The loading picture: a soft coral light falling from the top with dust drifting into the beam, and under it a row of
 * dots with a bright head that sweeps along and finishes with a coral wave. Every frame is a pure function of time.
 * Colours come from the theme tokens (--text for the ink dots, --action for the coral), read when it starts.
 */
export const LOADER_W = 320
export const LOADER_H = 132
const CELLS = 46
const CELL = 6.4
const SWEEP = 2.2   // seconds for one sweep of the bar

const hash = (n: number) => { const s = Math.sin(n * 127.1 + 3.7) * 43758.5453; return s - Math.floor(s) }
const clamp = (v: number) => Math.min(1, Math.max(0, v))
const smooth = (a: number, b: number, x: number) => { const k = clamp((x - a) / (b - a)); return k * k * (3 - 2 * k) }
const quint = (x: number) => { const k = clamp(x); return k * k * k * (k * (k * 6 - 15) + 10) }
const DUST = Array.from({ length: 34 }, (_, i) => ({ x: hash(i * 2.1) * LOADER_W, y: hash(i * 3.3) * LOADER_H, s: 0.5 + hash(i + 1) * 1.1, ph: hash(i * 7) * Math.PI * 2 }))
const RAYS = Array.from({ length: 12 }, (_, i) => ({ a: (hash(i) - 0.5) * 0.5, w: 0.5 + hash(i + 9), ph: hash(i + 3) * Math.PI * 2, l: 0.55 + hash(i + 5) * 0.45 }))

/** Draws the loader on `canvas` until the returned function is called. With reduced motion it draws one still frame. */
export function mountGlassLoader(canvas: HTMLCanvasElement): () => void {
  let g: CanvasRenderingContext2D | null
  try { g = canvas.getContext('2d') } catch { g = null }
  if (!g) return () => undefined
  const c = g
  const dpr = Math.min(2, window.devicePixelRatio || 1) * 1.2
  canvas.width = Math.round(LOADER_W * dpr); canvas.height = Math.round(LOADER_H * dpr)
  canvas.style.width = `${LOADER_W}px`; canvas.style.height = `${LOADER_H}px`
  const cs = getComputedStyle(document.documentElement)
  const ink = cs.getPropertyValue('--text').trim() || '#111'
  const coral = cs.getPropertyValue('--action').trim() || '#ff7a55'
  const reduced = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches

  function frame(t: number) {
    c.setTransform(dpr, 0, 0, dpr, 0, 0)
    c.clearRect(0, 0, LOADER_W, LOADER_H)
    const cx = LOADER_W / 2
    c.fillStyle = coral
    // the light: a wide soft cone, a few soft rays and a tall core, all in the coral at low strength
    let gr = c.createRadialGradient(cx, -30, 0, cx, -30, LOADER_H * 1.05)
    c.globalAlpha = 0.2; gr.addColorStop(0, coral); gr.addColorStop(1, 'transparent')
    c.fillStyle = gr; c.fillRect(0, 0, LOADER_W, LOADER_H)
    c.lineCap = 'round'
    for (const r of RAYS) {
      const len = LOADER_H * 0.8 * r.l, ex = cx + Math.tan(r.a) * len
      c.globalAlpha = 0.06 + 0.05 * (0.5 + 0.5 * Math.sin(t * 2.2 + r.ph))
      c.strokeStyle = coral; c.lineWidth = 2 + r.w * 3
      c.beginPath(); c.moveTo(cx + r.a * 8, 0); c.lineTo(ex, len); c.stroke()
    }
    c.save(); c.translate(cx, 0); c.scale(0.2, 1)
    gr = c.createRadialGradient(0, 0, 0, 0, 0, 120)
    gr.addColorStop(0, coral); gr.addColorStop(1, 'transparent')
    c.globalAlpha = 0.34; c.fillStyle = gr; c.fillRect(-120, 0, 240, 120); c.restore()
    // dust, drawn towards the beam
    c.fillStyle = coral
    for (const d of DUST) {
      let y = (d.y - t * 12) % LOADER_H; if (y < 0) y += LOADER_H
      const x = cx + (d.x - cx) * (0.35 + 0.65 * (1 - smooth(0, LOADER_H, LOADER_H - y)))
      c.globalAlpha = (0.2 + 0.4 * (0.5 + 0.5 * Math.sin(t * 2 + d.ph))) * clamp(1 - Math.abs(x - cx) / (LOADER_W * 0.5))
      c.beginPath(); c.arc(x, y, d.s, 0, Math.PI * 2); c.fill()
    }
    // the dot bar: the head sweeps along, lit dots behind it, a coral wave at the end, then it starts again
    const phase = (t % SWEEP) / SWEEP
    const lp = quint(phase / 0.82)
    const done = phase >= 0.82
    const fade = done ? 1 - smooth(0.92, 1, phase) : 1
    const x0 = (LOADER_W - CELLS * CELL) / 2, y0 = LOADER_H - 22
    for (let i = 0; i < CELLS; i++) {
      const f = i / CELLS
      const on = f < lp
      const head = Math.exp(-(((f - lp) * 40) ** 2))
      const wave = done ? Math.exp(-(((f - (phase - 0.82) * 6.5) * 8) ** 2)) : 0
      c.fillStyle = done ? coral : ink
      c.globalAlpha = (on ? (0.8 + 0.2 * wave) * fade : Math.max(0.1, head))
      c.beginPath(); c.arc(x0 + i * CELL + CELL / 2, y0, 2 + wave, 0, Math.PI * 2); c.fill()
    }
    c.globalAlpha = 1
  }

  frame(0.9)
  if (reduced) return () => undefined
  let raf = 0
  const t0 = performance.now()
  const tick = (now: number) => { frame((now - t0) / 1000 + 0.9); raf = requestAnimationFrame(tick) }
  raf = requestAnimationFrame(tick)
  return () => cancelAnimationFrame(raf)
}
