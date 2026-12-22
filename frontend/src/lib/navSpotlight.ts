// The spotlight navigation: an active pill that travels on springs (the edge in front is stiffer, so the pill
// stretches and settles), a dashed hover well that follows the pointer, labels that light up as the pill passes
// under them, and a field of dots drawn INSIDE the box you point at (and inside the pill for a moment after you
// arrive): dots near the pointer light up in the accent colour and the rest stay faint, so labels stay readable.
// Adapted from a "spotlight tabs" template: the motion numbers are the template's, the colours come from the design
// tokens (--color-spot-*) in both themes.
//
// React renders the markup once. This module steps the state every animation frame and writes positions and colours
// straight to the DOM (never React state), and is cleaned up on unmount.

const clamp = (v: number, a = 0, b = 1) => Math.min(b, Math.max(a, v))
const lerp = (a: number, b: number, u: number) => a + (b - a) * u
const smooth = (u: number) => { const v = clamp(u); return v * v * (3 - 2 * v) }

type RGB = readonly [number, number, number]
interface Spring { x: number; v: number; k: number; c: number }
const spring = (k: number, c: number): Spring => ({ x: 0, v: 0, k, c })
function pull(s: Spring, target: number, dt: number) {
  s.v += (s.k * (target - s.x) - s.c * s.v) * dt
  s.x += s.v * dt
}

// the template's motion numbers
const PILL_K0 = 300, PILL_K_LEAD = 230, PILL_K_TRAIL = 150, PILL_K_RATE = 6
const HOVER_K = 420, HOVER_C = 36, FADE_K = 200, FADE_C = 26
const POINTER_RATE = 14
const LIT_RATE = 9, COVER_SPAN = 0.7, COVER = 0.6, HOVER_LIT = 0.35
const DT_MAX = 0.04

interface Palette { dim: RGB; lit: RGB; icon: RGB; hover: RGB; ink: RGB; top: RGB; foot: RGB; flash: RGB; unlit: RGB }

function hex(value: string, fallback: RGB): RGB {
  const m = value.trim().match(/^#([0-9a-f]{6})$/i)
  if (!m) return fallback
  const n = parseInt(m[1] ?? '', 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}
function readPalette(): Palette {
  const style = getComputedStyle(document.documentElement)
  const get = (name: string, fallback: RGB) => hex(style.getPropertyValue(`--color-spot-${name}`), fallback)
  return {
    dim: get('dim', [90, 104, 98]), lit: get('lit', [245, 240, 232]), icon: get('icon', [242, 138, 36]),
    hover: get('hover-text', [23, 36, 33]), ink: get('ink', [11, 57, 53]), top: get('top', [242, 138, 36]),
    foot: get('foot', [201, 104, 11]), flash: get('flash', [255, 176, 102]), unlit: get('unlit', [207, 198, 182]),
  }
}
const mix = (a: RGB, b: RGB, u: number) => `rgb(${Math.round(lerp(a[0], b[0], u))},${Math.round(lerp(a[1], b[1], u))},${Math.round(lerp(a[2], b[2], u))})`

// ----------------------------------------------------------------------------------------------- the dots in the box
const PITCH = 7, DOT_RES = 2, REACH = 64
/**
 * Draws a field of dots filling a box (the hover well or the active pill). Dots near (px, py), the pointer, grow and take
 * the accent colour; the others stay small and faint. `strength` fades the field; `ink` colours the faint dots.
 */
function drawDots(g: CanvasRenderingContext2D, w: number, h: number, T: number, px: number, py: number, strength: number, accent: RGB, ink: RGB) {
  g.setTransform(DOT_RES, 0, 0, DOT_RES, 0, 0)
  g.clearRect(0, 0, w, h)
  if (strength < 0.01) return
  const ox = (w % PITCH) / 2, oy = (h % PITCH) / 2
  for (let y = oy + PITCH / 2; y < h; y += PITCH) {
    for (let x = ox + PITCH / 2; x < w; x += PITCH) {
      const d = Math.hypot(x - px, y - py)
      const k = smooth(1 - d / REACH) * (0.8 + 0.2 * Math.sin(T * 2.4 + x * 0.09 - y * 0.13))
      g.fillStyle = k > 0.05 ? `rgba(${accent.join(',')},${((0.16 + 0.5 * k) * strength).toFixed(3)})` : `rgba(${ink.join(',')},${(0.1 * strength).toFixed(3)})`
      g.beginPath(); g.arc(x, y, k > 0.05 ? 0.9 + 1.0 * k : 0.8, 0, Math.PI * 2); g.fill()
    }
  }
}

// ------------------------------------------------------------------------------------------------- the loop
/**
 * Runs the spotlight on a navigation element. It expects `.nav-link` children (one with the `active` class) and the
 * elements `[data-spot-part="pill" | "well" | "dots-well" | "dots-pill"]` inside it. `narrow` says whether the links run in a row.
 */
export function mountNavSpotlight(nav: HTMLElement, narrow: MediaQueryList): () => void {
  const pill = nav.querySelector<HTMLElement>('[data-spot-part="pill"]')
  const well = nav.querySelector<HTMLElement>('[data-spot-part="well"]')
  const dotsWell = nav.querySelector<HTMLCanvasElement>('[data-spot-part="dots-well"]')
  const dotsPill = nav.querySelector<HTMLCanvasElement>('[data-spot-part="dots-pill"]')
  if (!pill || !well || typeof requestAnimationFrame !== 'function') return () => {}
  let gWell: CanvasRenderingContext2D | null
  let gPill: CanvasRenderingContext2D | null
  try { gWell = dotsWell?.getContext('2d') ?? null; gPill = dotsPill?.getContext('2d') ?? null } catch { gWell = null; gPill = null }

  const reducedQuery = window.matchMedia('(prefers-reduced-motion: reduce)')
  let pal = readPalette()
  const themeWatch = new MutationObserver(() => { pal = readPalette() })
  themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })

  const L = spring(PILL_K0, 0), R = spring(PILL_K0, 0)
  const HL = spring(HOVER_K, HOVER_C), HR = spring(HOVER_K, HOVER_C), HO = spring(FADE_K, FADE_C)
  const ptr = { x: 0, y: 0 }, sm = { x: 0, y: 0 }
  let act = -1, dirK = 0, hov = -1, wake = 0, wakeUntil = 0
  let wasHover = false, wasNarrow: boolean | null = null, last: number | null = null, raf = 0, lit: number[] = []
  const written = new WeakMap<Element, Map<string, string>>()
  const css = (el: HTMLElement, prop: string, value: string) => {
    let seen = written.get(el)
    if (!seen) written.set(el, (seen = new Map()))
    if (seen.get(prop) === value) return
    seen.set(prop, value)
    el.style.setProperty(prop, value)
  }
  const links = () => [...nav.querySelectorAll<HTMLElement>('.nav-link')]

  const onOver = (e: PointerEvent) => {
    const link = (e.target as Element | null)?.closest?.('.nav-link')
    hov = link ? links().indexOf(link as HTMLElement) : -1
  }
  const onMove = (e: PointerEvent) => {
    const r = nav.getBoundingClientRect()
    ptr.x = e.clientX - r.left + nav.scrollLeft; ptr.y = e.clientY - r.top + nav.scrollTop
  }
  const onLeave = () => { hov = -1 }
  const onUp = (e: PointerEvent) => { if (e.pointerType !== 'mouse') hov = -1 } // a finger leaves no pointer behind
  nav.addEventListener('pointerover', onOver)
  nav.addEventListener('pointermove', onMove)
  nav.addEventListener('pointerleave', onLeave)
  nav.addEventListener('pointerup', onUp)

  const frame = (now: number) => {
    raf = requestAnimationFrame(frame)
    const T = now / 1000
    const dt = last === null ? 1 / 60 : Math.min(DT_MAX, Math.max(0, T - last))
    last = T
    const all = links()
    const idx = all.findIndex((l) => l.classList.contains('active'))
    const link = all[idx]
    const horizontal = narrow.matches
    // nothing to light until the links have a size (before first layout, or a page with no nav entry)
    const size = link ? (horizontal ? link.offsetWidth : link.offsetHeight) : 0
    if (!link || size === 0) { nav.removeAttribute('data-spot'); return }
    const reduced = reducedQuery.matches
    const edge = (l: HTMLElement): [number, number] => horizontal ? [l.offsetLeft, l.offsetLeft + l.offsetWidth] : [l.offsetTop, l.offsetTop + l.offsetHeight]
    const [a0, a1] = edge(link)

    if (lit.length !== all.length) lit = all.map((_, i) => (i === idx ? 1 : 0))
    const first = act === -1 || wasNarrow !== horizontal
    if (first) {
      L.x = a0; R.x = a1; L.v = R.v = 0; HL.x = a0; HR.x = a1
      act = idx; wasNarrow = horizontal
      lit = all.map((_, i) => (i === idx ? 1 : 0))
    }
    if (idx !== act) { dirK = idx > act ? 1 : -1; act = idx; wakeUntil = T + 1.6 } // the dots answer a change of page, then fade
    nav.setAttribute('data-spot', '')

    // the active pill: the edge in front is stiffer, so it runs ahead and the pill stretches
    const lead = dirK > 0 ? 'R' : 'L'
    L.k += ((lead === 'L' ? PILL_K_LEAD : PILL_K_TRAIL) - L.k) * Math.min(1, dt * PILL_K_RATE)
    R.k += ((lead === 'R' ? PILL_K_LEAD : PILL_K_TRAIL) - R.k) * Math.min(1, dt * PILL_K_RATE)
    L.c = 2 * Math.sqrt(L.k); R.c = 2 * Math.sqrt(R.k)
    pull(L, a0, dt); pull(R, a1, dt)
    if (reduced) { L.x = a0; R.x = a1; L.v = R.v = 0 }
    const w = Math.max(0, R.x - L.x)

    // the hover well: only on a tab that is not active; it follows softly and fades in and out
    const hovered = hov >= 0 && hov !== idx && all[hov]
    if (hovered) {
      const [h0, h1] = edge(all[hov] as HTMLElement)
      if (!wasHover && HO.x < 0.05) { HL.x = h0; HR.x = h1; HL.v = HR.v = 0 }
      pull(HL, h0, dt); pull(HR, h1, dt)
      if (reduced) { HL.x = h0; HR.x = h1; HL.v = HR.v = 0 }
    }
    wasHover = Boolean(hovered)
    pull(HO, hovered ? 1 : 0, dt)

    const speed = Math.abs(L.v) + Math.abs(R.v)
    const mid = L.x + w / 2
    // the pill shows its dots for a moment after a page change, never at rest
    const wakeT = !reduced && T < wakeUntil ? 1 : 0
    wake += (wakeT - wake) * Math.min(1, dt * (wakeT > wake ? 10 : 3.5))

    // write the pills (cross-axis geometry comes from the active link itself)
    if (horizontal) {
      css(pill, 'left', `${L.x}px`); css(pill, 'width', `${w}px`); css(pill, 'top', `${link.offsetTop}px`); css(pill, 'height', `${link.offsetHeight}px`)
    } else {
      css(pill, 'top', `${L.x}px`); css(pill, 'height', `${w}px`); css(pill, 'left', `${link.offsetLeft}px`); css(pill, 'width', `${link.offsetWidth}px`)
    }
    const hl = all[hov] ?? link
    if (horizontal) {
      css(well, 'left', `${HL.x}px`); css(well, 'width', `${Math.max(0, HR.x - HL.x)}px`); css(well, 'top', `${hl.offsetTop}px`); css(well, 'height', `${hl.offsetHeight}px`)
    } else {
      css(well, 'top', `${HL.x}px`); css(well, 'height', `${Math.max(0, HR.x - HL.x)}px`); css(well, 'left', `${hl.offsetLeft}px`); css(well, 'width', `${hl.offsetWidth}px`)
    }
    css(well, 'opacity', String(clamp(HO.x).toFixed(3)))
    // the light that falls into the pill from above: an accent flash on arrival
    const glow = `radial-gradient(60% 90% at 50% 0%, rgba(${pal.flash.join(',')},${0.1}), transparent 70%)`
    css(pill, 'background-image', glow)

    // labels and icons light up as the pill passes over them
    all.forEach((l, i) => {
      lit[i] = (lit[i] ?? 0) + ((i === idx ? 1 : 0) - (lit[i] ?? 0)) * Math.min(1, dt * LIT_RATE)
      const [e0, e1] = edge(l)
      const wd = e1 - e0 || 1
      const c = e0 + wd / 2
      const cov = clamp(1 - Math.abs(c - mid) / (wd * COVER_SPAN))
      const over = clamp((Math.min(L.x + w, e1) - Math.max(L.x, e0)) / wd)
      const gate = clamp((over - 0.55) / 0.4)
      const k = Math.max(cov * COVER, lit[i] ?? 0) * gate
      const hk = hov === i && i !== idx ? HOVER_LIT : 0
      css(l, 'color', hk > k ? mix(pal.dim, pal.hover, hk) : mix(pal.dim, pal.lit, Math.max(k, hk)))
      // once the pill has come to rest under its tab, the tab carries the pill's colour itself (same box, same glow):
      // the label then has a real background of its own, which is what assistive and automated contrast checks read
      const settled = i === idx && Math.abs(L.x - a0) < 0.6 && Math.abs(R.x - a1) < 0.6 && speed < 2
      l.toggleAttribute('data-settled', settled)
      css(l, 'background-image', settled ? glow : '')
      const icon = l.querySelector<HTMLElement>('svg')
      if (icon) css(icon, 'color', (lit[i] ?? 0) > 0.02 ? mix(pal.dim, pal.icon, (lit[i] ?? 0) * gate) : '')
    })

    // the dots: inside the hover well while you point at an item, inside the pill for a moment after you arrive.
    // They are drawn under the labels, light and small, so the words stay clear.
    sm.x += (ptr.x - sm.x) * Math.min(1, dt * POINTER_RATE); sm.y += (ptr.y - sm.y) * Math.min(1, dt * POINTER_RATE)
    const paintDots = (canvas: HTMLCanvasElement | null, ctx: CanvasRenderingContext2D | null, box: HTMLElement, strength: number, lx: number, ly: number, ox: number, oy: number, bw: number, bh: number) => {
      if (!canvas || !ctx) return
      const on = strength > 0.01 && bw > 4 && bh > 4
      canvas.classList.toggle('is-on', on)
      if (!on) return
      const cw = Math.round(bw * DOT_RES), ch = Math.round(bh * DOT_RES)
      if (canvas.width !== cw) canvas.width = cw
      if (canvas.height !== ch) canvas.height = ch
      css(canvas, 'left', `${ox}px`); css(canvas, 'top', `${oy}px`); css(canvas, 'width', `${bw}px`); css(canvas, 'height', `${bh}px`)
      drawDots(ctx, bw, bh, T, lx, ly, strength, pal.top, box === well ? pal.ink : pal.lit)
    }
    const hb = all[hov] ?? link
    const wellX = horizontal ? HL.x : hb.offsetLeft, wellY = horizontal ? hb.offsetTop : HL.x
    const wellW = horizontal ? Math.max(0, HR.x - HL.x) : hb.offsetWidth, wellH = horizontal ? hb.offsetHeight : Math.max(0, HR.x - HL.x)
    paintDots(dotsWell, gWell, well, clamp(HO.x), sm.x - wellX, sm.y - wellY, wellX, wellY, wellW, wellH)
    const pillX = horizontal ? L.x : link.offsetLeft, pillY = horizontal ? link.offsetTop : L.x
    const pillW = horizontal ? w : link.offsetWidth, pillH = horizontal ? link.offsetHeight : w
    paintDots(dotsPill, gPill, pill, clamp(wake) * 0.9, pillW / 2 + Math.sin(T * 1.3) * pillW * 0.25, pillH / 2, pillX, pillY, pillW, pillH)
  }
  raf = requestAnimationFrame(frame)

  return () => {
    cancelAnimationFrame(raf)
    themeWatch.disconnect()
    nav.removeEventListener('pointerover', onOver)
    nav.removeEventListener('pointermove', onMove)
    nav.removeEventListener('pointerleave', onLeave)
    nav.removeEventListener('pointerup', onUp)
    nav.removeAttribute('data-spot')
    dotsWell?.classList.remove('is-on'); dotsPill?.classList.remove('is-on')
    links().forEach((l) => { l.style.removeProperty('color'); l.style.removeProperty('background-image'); l.removeAttribute('data-settled'); l.querySelector<HTMLElement>('svg')?.style.removeProperty('color') })
  }
}
