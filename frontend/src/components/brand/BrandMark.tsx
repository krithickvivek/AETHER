/**
 * THE ONE PLACE THE AETHER SYMBOL LIVES.
 * Every logo placement (sidebar, mobile header, loading screen) renders <BrandMark />, so replacing the symbol later means
 * replacing the <svg> below (and public/favicon.svg) with the approved artwork. Nothing else in the application knows what the
 * symbol looks like. The mark below is the existing interim symbol; it is deliberately not a reconstruction of the approved logo.
 * It draws with `currentColor`, so the surrounding CSS decides its colour per theme.
 */
export function BrandMark({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 28 28" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d="M6 23 14 6l8 17" />
      <path d="M9.6 17h8.8" />
      <circle cx="14" cy="2.6" r="0.9" fill="currentColor" stroke="none" />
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
