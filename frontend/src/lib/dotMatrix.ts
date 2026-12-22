/**
 * Dot-matrix digits (5 × 7 dots) drawn on canvas, rolling like an odometer, and a row of dots for a progress bar.
 * Adapted from a "glass pill menu" template. Ink dots on pale unlit dots; colours come from the theme (--text, --action).
 */
const TAU = Math.PI * 2
const clamp = (v: number) => Math.min(1, Math.max(0, v))
const smooth = (a: number, b: number, x: number) => { const k = clamp((x - a) / (b - a)); return k * k * (3 - 2 * k) }

const GL: Record<string, string> = {
  '0': '01110100011001110101110011000101110', '1': '00100011000010000100001000010001110',
  '2': '01110100010000100010001000100011111', '3': '11111000100010000010000011000101110',
  '4': '00010001100101010010111110001000010', '5': '11111100001111000001000011000101110',
  '6': '00110010001000011110100011000101110', '7': '11111000010001000100010000100001000',
  '8': '01110100011000101110100011000101110', '9': '01110100011000101111000010001001100',
  '%': '11000110010001000100010000100110011', ' ': '0'.repeat(35),
}

export interface Colours { ink: string; accent: string }
export function readColours(): Colours {
  const cs = getComputedStyle(document.documentElement)
  return { ink: cs.getPropertyValue('--text').trim() || '#111', accent: cs.getPropertyValue('--action').trim() || '#ff7a55' }
}

export function sizeCanvas(cv: HTMLCanvasElement, w: number, h: number): CanvasRenderingContext2D | null {
  const dpr = Math.min(2, window.devicePixelRatio || 1) * 1.2
  if (cv.dataset.w !== String(w)) {
    cv.dataset.w = String(w)
    cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr)
    cv.style.width = `${w}px`; cv.style.height = `${h}px`
  }
  let c: CanvasRenderingContext2D | null
  try { c = cv.getContext('2d') } catch { c = null }
  c?.setTransform(dpr, 0, 0, dpr, 0, 0)
  return c
}

interface Slot { from: string; to: string; k: number }

/** "NNN%" for 0..100: each digit rolls into the next over the last quarter of its step */
export function digitsAt(v: number): Slot[] {
  const n = Math.min(100, Math.max(0, v))
  const roll = (f: number) => smooth(0.75, 1, f)
  const slot = (from: string, to: string, k: number): Slot => ({ from, to, k })
  const out: Slot[] = []
  out.push(n >= 100 ? slot('1', '1', 0) : slot(' ', '1', n > 99 ? roll(n - 99) : 0))
  const td = Math.floor(n / 10) % 10
  out.push(n >= 100 ? slot('0', '0', 0) : n < 10 ? slot(' ', '1', n > 9 ? roll(n - 9) : 0) : slot(String(td), String((td + 1) % 10), n % 10 > 9 ? roll((n % 10) - 9) : 0))
  const ud = Math.floor(n) % 10
  out.push(n >= 100 ? slot('0', '0', 0) : slot(String(ud), String((ud + 1) % 10), roll(n - Math.floor(n))))
  out.push(slot('%', '%', 0))
  return out
}

/** The rolling number: pale unlit dots, ink dots that shimmer a little */
export function drawNumber(cv: HTMLCanvasElement, slots: Slot[], cell: number, t: number, col: Colours) {
  const w = (slots.length * 6 - 1) * cell, h = 7 * cell
  const c = sizeCanvas(cv, w, h)
  if (!c) return
  c.clearRect(0, 0, w, h)
  slots.forEach((s, k) => {
    const x0 = k * 6 * cell
    c.fillStyle = col.ink; c.globalAlpha = 0.1
    for (let r = 0; r < 7; r++) for (let q = 0; q < 5; q++) { c.beginPath(); c.arc(x0 + q * cell + cell / 2, r * cell + cell / 2, cell * 0.32, 0, TAU); c.fill() }
    c.save(); c.beginPath(); c.rect(x0 - 2, 0, 5 * cell + 4, h); c.clip()
    for (const [g, off] of [[GL[s.from] ?? '', -s.k * h], [GL[s.to] ?? '', (1 - s.k) * h]] as [string, number][]) {
      for (let r = 0; r < 7; r++) for (let q = 0; q < 5; q++) {
        if (g[r * 5 + q] !== '1') continue
        const y = r * cell + cell / 2 + off
        if (y < -cell || y > h + cell) continue
        c.globalAlpha = 0.7 + 0.3 * Math.sin(t * 7 - q * 0.6 - r * 0.4 - k)
        c.fillStyle = col.ink
        c.beginPath(); c.arc(x0 + q * cell + cell / 2, y, cell * 0.34, 0, TAU); c.fill()
      }
    }
    c.restore()
  })
  c.globalAlpha = 1
}

/** The dot bar: lit dots up to `progress` (0..1) with a bright head */
export function drawBar(cv: HTMLCanvasElement, progress: number, col: Colours, cells = 46, cell = 6.4) {
  const c = sizeCanvas(cv, cells * cell, cell)
  if (!c) return
  c.clearRect(0, 0, cells * cell, cell)
  c.fillStyle = col.ink
  for (let i = 0; i < cells; i++) {
    const f = i / cells
    const head = Math.exp(-(((f - progress) * 40) ** 2))
    c.globalAlpha = f < progress ? 0.85 : Math.max(0.12, head)
    c.beginPath(); c.arc(i * cell + cell / 2, cell / 2, 2, 0, TAU); c.fill()
  }
  c.globalAlpha = 1
}
