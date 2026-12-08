/**
 * THE ONE PLACE THE AETHER SYMBOL LIVES.
 * Every logo placement (sidebar, mobile header, loading screen) renders <BrandMark />, and public/favicon.svg carries the
 * same drawing, so changing the symbol means changing the <svg> below and that one file.
 * The symbol is a bold, rounded "A" with a four-point star at its upper right corner. The A draws with `currentColor`
 * (the surrounding CSS picks it per theme); the star is the coral action colour.
 */
export function BrandMark({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 28 28" fill="none" aria-hidden="true" focusable="false">
      <g stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
        <path d="M4.5 24.5 12.5 5.5l8 19" />
        <path d="M8.2 18.4h8.6" />
      </g>
      <path className="brand-star" d="M22.6 1.6l1.15 3.6 3.6 1.15-3.6 1.15-1.15 3.6-1.15-3.6-3.6-1.15 3.6-1.15z" />
    </svg>
  )
}

/** The symbol plus the wordmark, as used at the top of the sidebar. */
export function BrandLockup({ showTagline = true }: { showTagline?: boolean }) {
  return (
    <>
      <span className="brand-mark" aria-hidden="true"><BrandMark /></span>
      <span>
        <span className="brand-name">AETHER</span>
        {showTagline ? <span className="brand-sub">Engineering workspace</span> : null}
      </span>
    </>
  )
}
