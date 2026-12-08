// The spotlight navigation: an active pill that travels on springs (the edge in front is stiffer, so the pill
// stretches and settles), a dashed hover well that follows the pointer, labels that light up as the pill passes
// under them, and, in the narrow tab row, a beam of dots over the active tab that thins to a thread while the pill
// travels and blooms in the accent colour when it arrives. Adapted from a "spotlight tabs" template: the motion
// numbers are the template's, the colours come from the design tokens (--color-spot-*) in both themes.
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
const SPEED_THIN = 35, FOCUS_THIN = 0.12, FOCUS_K = 90, FOCUS_C = 17, FOCUS_MAX = 1.25
const BLOOM = 0.75, REARM = 0.4, PULSE_DECAY = 0.12
const FOLLOW_RATE = 9, TILT_RATE = 6, TILT = -0.05, TILT_MAX = 10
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
const mixRaw = (a: RGB, b: RGB, u: number) => `${Math.round(lerp(a[0], b[0], u))},${Math.round(lerp(a[1], b[1], u))},${Math.round(lerp(a[2], b[2], u))}`

// ----------------------------------------------------------------------------------------------- the dot beam
// The template's beam, scaled to the size of a tab row (S = 0.4): dots on a grid that stays put while the canvas
// travels, a cone that switches them on, nine breathing rays at its edges, dashed ghost rings and drifting dust.
const S = 0.4
const PITCH = 20 * S, R_TOP = 1.9 * S + 0.25, R_FOOT = 6.1 * S, R_UNLIT = 1.5 * S + 0.1, RING_WIDTH = 1.2 * S + 0.2
const RING_DASH = [2 * S, 2.4 * S], RING_ALPHA = 0.34, EDGE = 0.45, RING_MIN = 3.2 * S
const BEAM_W = 160
const BEAM_RES = 2

const DUST = Array.from({ length: 18 }, () => ({ x: Math.random(), y: Math.random(), s: (0.4 + Math.random() * 1.3) * S + 0.2, v: 0.03 + Math.random() * 0.08, p: Math.random() * 6 }))
const RAYS = Array.from({ length: 9 }, (_, i) => ({ o: (i - 4) / 4, a: 0.25 + Math.random() * 0.5, p: Math.random() * 6, s: 0.6 + Math.random() * 0.8 }))

/**
 * One frame of the beam. It is drawn in "beam space" (x across the beam, y up from the foot at y = H) and, in the
 * sidebar, turned a quarter so it shines to the right of the item instead of up. `alpha` fades the whole beam in and out.
 */
function drawBeam(g: CanvasRenderingContext2D, pal: Palette, H: number, T: number, w: number, focus: number, pulse: number, bm: number, tilt: number, vertical: boolean, alpha: number) {
  const W = BEAM_W
  const rowFoot = H - 3
  if (vertical) g.setTransform(0, BEAM_RES, -BEAM_RES, 0, H * BEAM_RES, 0)
  else g.setTransform(BEAM_RES, 0, 0, BEAM_RES, 0, 0)
  g.globalAlpha = 1
  g.clearRect(0, 0, W, H)
  g.globalAlpha = alpha
  const f = clamp(focus)
  const top = (4 + 6 * f) * S, bot = lerp(14 * S, w * 0.95, f)
  const lean = Math.tan((tilt * Math.PI) / 180)
  const rays = RAYS.map((r) => ({ cx: r.o * bot * 0.36, br: 0.55 + 0.45 * Math.sin(T * r.s + r.p), a: r.a }))
  const lit = (x: number, y: number) => {
    if (y > rowFoot + 1) return 0
    const yy = y / H
    const dx = x - (W / 2 + (y - H) * lean)
    let breath = 0, sum = 0
    rays.forEach((r) => {
      const k = 1 / (1 + Math.abs(dx - r.cx * yy) / (14 * S))
      breath += k * r.a * r.br
      sum += k * r.a
    })
    const half = (lerp(top, bot, yy) / 2) * lerp(1, 0.82 + 0.36 * (breath / sum), f) + PITCH / 2
    return clamp((half - Math.abs(dx)) / (PITCH * 0.45))
  }
  const hot = smooth((f - 0.5) / 0.3)
  const first = Math.ceil((bm - W / 2) / PITCH)
  for (let k = first; ; k++) {
    const x = k * PITCH - bm + W / 2
    if (x > W) break
    const side = smooth((W / 2 - 8 * S - Math.abs(x - W / 2)) / (60 * S))
    for (let y = rowFoot; y > 0; y -= PITCH) {
      const yy = y / H
      const rise = smooth((yy - 0.08) / 0.4)
      const on = lit(x, y)
      const size = lerp(R_TOP, R_FOOT, Math.pow(yy, 1.5))
      if (on >= EDGE) {
        const r = size * lerp(0.72, 1, (on - EDGE) / (1 - EDGE)) * (1 + 0.12 * pulse)
        const accent: RGB = [0, 1, 2].map((i) => lerp(lerp(pal.top[i] ?? 0, pal.foot[i] ?? 0, yy), pal.flash[i] ?? 0, clamp(pulse))) as unknown as RGB
        g.fillStyle = `rgba(${mixRaw(pal.ink, accent, hot)},${(lerp(0.25, 1, rise) * side).toFixed(3)})`
        g.beginPath(); g.arc(x, y, r, 0, Math.PI * 2); g.fill()
        continue
      }
      g.fillStyle = `rgba(${pal.unlit.join(',')},${(rise * side).toFixed(3)})`
      g.beginPath(); g.arc(x, y, R_UNLIT, 0, Math.PI * 2); g.fill()
      if (on > 0.02 && size > RING_MIN) {
        g.strokeStyle = `rgba(${pal.ink.join(',')},${(RING_ALPHA * smooth(on / EDGE + 0.35) * rise * side * hot).toFixed(3)})`
        g.lineWidth = RING_WIDTH
        g.setLineDash(RING_DASH)
        g.beginPath(); g.arc(x, y, size, 0, Math.PI * 2); g.stroke()
        g.setLineDash([])
      }
    }
  }
  DUST.forEach((d) => {
    const yy = (((d.y - T * d.v) % 1) + 1) % 1
    const half = lerp(top, bot, yy) / 2
    const xx = W / 2 + (yy * H - H) * lean + (d.x - 0.5) * 2 * half * 0.9 + Math.sin(T + d.p) * 3 * S
    g.fillStyle = `rgba(${mixRaw(pal.ink, pal.foot, hot)},${((0.12 + 0.45 * yy) * (0.5 + 0.5 * Math.sin(T * 2 + d.p)) * f).toFixed(3)})`
    g.beginPath(); g.arc(xx, yy * H, d.s, 0, Math.PI * 2); g.fill()
  })
  g.globalAlpha = 1
}

// ------------------------------------------------------------------------------------------------- the loop
/**
 * Runs the spotlight on a navigation element. It expects `.nav-link` children (one with the `active` class) and the
 * elements `[data-spot-part="pill" | "well" | "beam"]` inside it. `narrow` says whether the links run in a row.
 */
export function mountNavSpotlight(nav: HTMLElement, narrow: MediaQueryList): () => void {
  const pill = nav.querySelector<HTMLElement>('[data-spot-part="pill"]')
  const well = nav.querySelector<HTMLElement>('[data-spot-part="well"]')
  const beam = nav.querySelector<HTMLCanvasElement>('[data-spot-part="beam"]')
  const beamSide = nav.parentElement?.querySelector<HTMLCanvasElement>('[data-spot-part="beam-side"]') ?? null
  if (!pill || !well || typeof requestAnimationFrame !== 'function') return () => {}
  let g: CanvasRenderingContext2D | null = null
  let gSide: CanvasRenderingContext2D | null = null
  try { g = beam?.getContext('2d') ?? null; gSide = beamSide?.getContext('2d') ?? null } catch { g = null; gSide = null }

  const reducedQuery = window.matchMedia('(prefers-reduced-motion: reduce)')
  let pal = readPalette()
  const themeWatch = new MutationObserver(() => { pal = readPalette() })
  themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })

  const L = spring(PILL_K0, 0), R = spring(PILL_K0, 0)
  const HL = spring(HOVER_K, HOVER_C), HR = spring(HOVER_K, HOVER_C), HO = spring(FADE_K, FADE_C)
  const FO = { x: 1, v: 0 }
  let BM = 0, SK = 0, pulse = 0, bloomed = true, act = -1, dirK = 0, hov = -1, wake = 0, wakeUntil = 0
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
  const onLeave = () => { hov = -1 }
  const onUp = (e: PointerEvent) => { if (e.pointerType !== 'mouse') hov = -1 } // a finger leaves no pointer behind
  nav.addEventListener('pointerover', onOver)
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
      BM = a0 + (a1 - a0) / 2; SK = 0; act = idx; wasNarrow = horizontal
      lit = all.map((_, i) => (i === idx ? 1 : 0))
    }
    if (idx !== act) { dirK = idx > act ? 1 : -1; act = idx; wakeUntil = T + 1.6 } // the beam answers a change of page, then fades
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

    // the beam focuses into a thread while the pill moves fast, and blooms when it opens up again
    const speed = Math.abs(L.v) + Math.abs(R.v)
    FO.v += (FOCUS_K * ((speed > SPEED_THIN ? FOCUS_THIN : 1) - FO.x) - FOCUS_C * FO.v) * dt
    FO.x += FO.v * dt
    const fo = clamp(FO.x, 0, FOCUS_MAX)
    if (fo > BLOOM && !bloomed) { bloomed = true; pulse = 1 }
    if (fo < REARM) bloomed = false
    pulse *= Math.pow(PULSE_DECAY, dt)
    const mid = L.x + w / 2
    // the beam shines on whatever the pointer is on (the active item, or the one under the well); it follows with a lag
    const bmT = hovered ? (HL.x + HR.x) / 2 : mid
    const coneW = hovered ? Math.max(1, HR.x - HL.x) : w
    BM += (bmT - BM) * Math.min(1, dt * FOLLOW_RATE)
    SK += ((bmT - BM) * TILT - SK) * Math.min(1, dt * TILT_RATE)
    if (reduced) { BM = bmT; SK = 0 }
    // it shows only while someone points at an item (or for a moment after a page change), never at rest
    const wakeT = !reduced && (hov >= 0 || T < wakeUntil) ? 1 : 0
    wake += (wakeT - wake) * Math.min(1, dt * (wakeT > wake ? 10 : 3.5))

    // write the pills (cross-axis geometry comes from the active link itself)
    if (horizontal) {
      css(pill, 'left', `${L.x}px`); css(pill, 'width', `${w}px`); css(pill, 'top', `${link.offsetTop}px`); css(pill, 'height', `${link.offsetHeight}px`)
    } else {
      css(pill, 'top', `${L.x}px`); css(pill, 'height', `${w}px`); css(pill, 'left', `${link.offsetLeft}px`); css(pill, 'width', `${link.offsetWidth}px`)
    }
    const hl = all[hov] ?? link
    const f = clamp(fo)
    if (horizontal) {
      css(well, 'left', `${HL.x}px`); css(well, 'width', `${Math.max(0, HR.x - HL.x)}px`); css(well, 'top', `${hl.offsetTop}px`); css(well, 'height', `${hl.offsetHeight}px`)
    } else {
      css(well, 'top', `${HL.x}px`); css(well, 'height', `${Math.max(0, HR.x - HL.x)}px`); css(well, 'left', `${hl.offsetLeft}px`); css(well, 'width', `${hl.offsetWidth}px`)
    }
    css(well, 'opacity', String(clamp(HO.x).toFixed(3)))
    // the light that falls into the pill from above: an accent flash on arrival
    const glow = `radial-gradient(60% 90% at 50% 0%, rgba(${pal.flash.join(',')},${(0.1 * f + 0.4 * pulse).toFixed(3)}), transparent 70%)`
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

    // the beam: above the item in the tab row, to the right of it in the sidebar
    const alpha = clamp(wake) * 0.92
    const tilt = clamp(SK, -TILT_MAX, TILT_MAX)
    const aim = (canvas: HTMLCanvasElement | null, ctx: CanvasRenderingContext2D | null, on: boolean) => {
      if (!canvas || !ctx) return false
      const show = on && alpha > 0.01
      canvas.classList.toggle('is-on', show)
      return show
    }
    if (horizontal) {
      const H = link.offsetTop
      if (beamSide) beamSide.classList.remove('is-on')
      if (beam && g && aim(beam, g, H >= 10)) {
        const bw = BEAM_W * BEAM_RES, bh = Math.round(H * BEAM_RES)
        if (beam.width !== bw) beam.width = bw
        if (beam.height !== bh) beam.height = bh
        css(beam, 'width', `${BEAM_W}px`); css(beam, 'height', `${H}px`); css(beam, 'left', `${BM - BEAM_W / 2}px`)
        drawBeam(g, pal, H, T, coneW, fo, pulse, BM, tilt, false, alpha)
      }
    } else {
      if (beam) beam.classList.remove('is-on')
      const LEN = 76
      if (beamSide && gSide && aim(beamSide, gSide, true)) {
        const bw = LEN * BEAM_RES, bh = BEAM_W * BEAM_RES
        if (beamSide.width !== bw) beamSide.width = bw
        if (beamSide.height !== bh) beamSide.height = bh
        // positions are relative to the sidebar: the nav's own offset plus the link's, less the nav's scroll
        css(beamSide, 'width', `${LEN}px`); css(beamSide, 'height', `${BEAM_W}px`)
        css(beamSide, 'left', `${nav.offsetLeft + link.offsetLeft + link.offsetWidth - 6}px`)
        css(beamSide, 'top', `${nav.offsetTop - nav.scrollTop + BM - BEAM_W / 2}px`)
        drawBeam(gSide, pal, LEN, T, coneW, fo, pulse, BM, tilt, true, alpha)
      }
    }
  }
  raf = requestAnimationFrame(frame)

  return () => {
    cancelAnimationFrame(raf)
    themeWatch.disconnect()
    nav.removeEventListener('pointerover', onOver)
    nav.removeEventListener('pointerleave', onLeave)
    nav.removeEventListener('pointerup', onUp)
    nav.removeAttribute('data-spot')
    beamSide?.classList.remove('is-on')
    links().forEach((l) => { l.style.removeProperty('color'); l.style.removeProperty('background-image'); l.removeAttribute('data-settled'); l.querySelector<HTMLElement>('svg')?.style.removeProperty('color') })
  }
}
