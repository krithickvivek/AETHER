/**
 * THE ONE PLACE THE AETHER SYMBOL LIVES.
 * Every logo placement (sidebar, mobile header, loading screen) renders <BrandMark />, and public/favicon.svg carries the
 * same drawing, so changing the symbol means changing the <svg> below and that one file.
 * The symbol is a sharp, faceted "A" cut from two blades, with a four-point star at its upper right corner. The A draws with `currentColor`
 * (the surrounding CSS picks it per theme); the star is the coral action colour.
 */
export function BrandMark({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 28 28" fill="none" aria-hidden="true" focusable="false">
      <g fill="currentColor">
        <path d="M2 26 12.2 4l3.2 6.8L7.8 26z" />
        <path d="M16.6 13.4 24.6 26h-6.2l-5.2-9.8z" />
      </g>
      <path className="brand-star" d="M23 1.2l1.2 3.7 3.7 1.2-3.7 1.2L23 11l-1.2-3.7-3.7-1.2 3.7-1.2z" />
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
