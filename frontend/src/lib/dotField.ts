/**
 * The dotted ground behind every page: a fine grid of dots that reacts very slightly to the pointer. Dots near the
 * pointer lean away from it, grow a touch and warm towards the coral action colour, then settle back. Everything is
 * eased, so it feels like the ground is breathing, not like an effect. Colours come from the theme tokens
 * (--dotfield, --action), so both themes work. With reduced motion the grid is drawn still.
 */
const PITCH = 26
const RADIUS = 1.15
const REACH = 150     // how far from the pointer the dots react (px)
const PUSH = 5.5      // the most a dot leans away (px)
const GROW = 0.85     // the most a dot grows (px of radius)

export function mountDotField(canvas: HTMLCanvasElement): () => void {
  let g: CanvasRenderingContext2D | null
  try { g = canvas.getContext('2d') } catch { g = null }
  if (!g) return () => undefined
  const ctx = g
  const reducedQuery = typeof window.matchMedia === 'function' ? window.matchMedia('(prefers-reduced-motion: reduce)') : null
  let w = 0, h = 0, dpr = 1
  let base = '#ccc', warm = '#f87'
  // the pointer: target and the eased position; `power` fades the reaction in and out
  let tx = -9999, ty = -9999, px = -9999, py = -9999, power = 0, powerT = 0
  let raf = 0, last = 0

  function readColours() {
    const cs = getComputedStyle(document.documentElement)
    base = cs.getPropertyValue('--dotfield').trim() || base
    warm = cs.getPropertyValue('--action').trim() || warm
  }
  function resize() {
    dpr = Math.min(2, window.devicePixelRatio || 1)
    w = window.innerWidth; h = window.innerHeight
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr)
    canvas.style.width = `${w}px`; canvas.style.height = `${h}px`
    schedule()
  }
  function draw() {
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.clearRect(0, 0, w, h)
    const ox = (w % PITCH) / 2, oy = (h % PITCH) / 2
    ctx.fillStyle = base
    ctx.globalAlpha = 1
    ctx.beginPath()
    const near: [number, number, number][] = []
    for (let y = oy; y < h + PITCH; y += PITCH) {
      for (let x = ox; x < w + PITCH; x += PITCH) {
        const dx = x - px, dy = y - py
        const d = Math.hypot(dx, dy)
        if (power < 0.01 || d > REACH) { ctx.moveTo(x + RADIUS, y); ctx.arc(x, y, RADIUS, 0, Math.PI * 2) }
        else near.push([x, y, d])
      }
    }
    ctx.fill()
    for (const [x, y, d] of near) {
      const f = (1 - d / REACH) ** 2 * power            // 0..1, softest at the edge of the reach
      const away = d > 0.01 ? PUSH * f / d : 0
      const nx = x + (x - px) * away, ny = y + (y - py) * away
      ctx.globalAlpha = 1
      ctx.fillStyle = base
      ctx.beginPath(); ctx.arc(nx, ny, RADIUS + GROW * f, 0, Math.PI * 2); ctx.fill()
      if (f > 0.04) {
        ctx.globalAlpha = Math.min(0.85, f * 1.1)
        ctx.fillStyle = warm
        ctx.beginPath(); ctx.arc(nx, ny, RADIUS + GROW * f, 0, Math.PI * 2); ctx.fill()
      }
    }
    ctx.globalAlpha = 1
  }
  function step(now: number) {
    raf = 0
    const dt = Math.min(0.05, (now - last) / 1000 || 0.016); last = now
    const k = 1 - Math.exp(-dt * 9)
    px += (tx - px) * k; py += (ty - py) * k
    power += (powerT - power) * (1 - Math.exp(-dt * 5))
    draw()
    const settled = Math.abs(tx - px) < 0.3 && Math.abs(ty - py) < 0.3 && Math.abs(powerT - power) < 0.004
    if (settled && powerT === 0) { power = 0; draw(); return }
    if (!settled || powerT > 0) raf = requestAnimationFrame(step)
  }
  function schedule() {
    if (reducedQuery?.matches) { power = 0; draw(); return }
    if (!raf) { last = performance.now(); raf = requestAnimationFrame(step) }
  }
  function onMove(e: PointerEvent) {
    if (e.pointerType === 'touch') return
    if (powerT === 0 && power < 0.01) { px = e.clientX; py = e.clientY }   // appear where the pointer is, no sweep across the page
    tx = e.clientX; ty = e.clientY; powerT = 1
    schedule()
  }
  function onLeave() { powerT = 0; schedule() }
  function onTheme() { readColours(); schedule() }

  readColours(); resize()
  window.addEventListener('resize', resize)
  window.addEventListener('pointermove', onMove, { passive: true })
  document.documentElement.addEventListener('pointerleave', onLeave)
  window.addEventListener('blur', onLeave)
  const mo = new MutationObserver(onTheme)
  mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
  return () => {
    cancelAnimationFrame(raf); mo.disconnect()
    window.removeEventListener('resize', resize)
    window.removeEventListener('pointermove', onMove)
    document.documentElement.removeEventListener('pointerleave', onLeave)
    window.removeEventListener('blur', onLeave)
  }
}
