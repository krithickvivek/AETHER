import { useId } from 'react'

/**
 * Atmospheric artwork for the dashboard hero: a flowing mesh of fine wave lines. Pure SVG paths generated once from
 * a few sine terms (no image, no animation, no dependency); colours come from the --color-wave* and --color-action tokens.
 * The left side fades out so text placed over it stays readable.
 */
const W = 1200
const H = 360
const LINES = 30

const wave = (index: number): string => {
  const t = index / (LINES - 1)
  const base = 70 + t * 230
  const amp = 26 + 46 * Math.sin(t * Math.PI)
  const phase = t * 2.4
  const points: string[] = []
  for (let x = 0; x <= W; x += 20) {
    const u = x / W
    const y = base
      + amp * Math.sin(u * 5.2 + phase)
      + amp * 0.45 * Math.sin(u * 11.5 - phase * 1.7)
      - 38 * u * (1 - t)
    points.push(`${x === 0 ? 'M' : 'L'}${x} ${y.toFixed(1)}`)
  }
  return points.join(' ')
}

const PATHS = Array.from({ length: LINES }, (_, index) => wave(index))

export function WaveMesh({ className = '' }: { className?: string }) {
  const id = useId().replace(/:/g, '')
  return (
    <svg className={`wave-mesh ${className}`.trim()} viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="xMaxYMid slice" aria-hidden="true" focusable="false">
      <defs>
        <linearGradient id={`${id}f`} x1="0" x2="1" y1="0" y2="0">
          <stop offset="0" stopColor="#000" />
          <stop offset="0.38" stopColor="#333" />
          <stop offset="0.72" stopColor="#fff" />
        </linearGradient>
        <mask id={`${id}m`}><rect width={W} height={H} fill={`url(#${id}f)`} /></mask>
      </defs>
      <g mask={`url(#${id}m)`} fill="none" strokeLinecap="round" strokeLinejoin="round">
        {PATHS.map((d, index) => (
          <path
            key={index}
            d={d}
            className={index === 19 ? 'wave-accent' : index % 3 === 0 ? 'wave-strong' : 'wave-soft'}
            strokeWidth={index === 19 ? 1.6 : 1}
          />
        ))}
      </g>
    </svg>
  )
}
