import type { EvidenceRef } from '../../api/types'

/** Whether a statement was read directly in a file (observed) or is a conclusion drawn from what was read (inferred). */
export function BasisTag({ basis, confidence }: { basis: string | null | undefined; confidence?: string | null }) {
  if (!basis) return null
  const inferred = basis === 'inferred'
  return (
    <span className={`tag${inferred ? '' : ' tag-accent'}`} title={inferred ? 'A conclusion drawn from what was read; check it against the cited files.' : 'Read directly in the cited file.'}>
      {basis}{inferred && confidence ? `, ${confidence} confidence` : ''}
    </span>
  )
}

/** What a review statement is: a fact read in a file, a possible problem (never a confirmed bug), or something that was not analysed. */
export function LabelTag({ label }: { label: string | null | undefined }) {
  if (!label) return null
  const titles: Record<string, string> = {
    'confirmed observation': 'Read directly in the cited file.',
    'potential issue': 'A possible problem inferred from a pattern. It has not been run or confirmed; check it against the cited line.',
    'not analysed': 'AETHER did not look at this.',
  }
  return <span className={`tag${label === 'confirmed observation' ? ' tag-accent' : ''}`} title={titles[label]}>{label}</span>
}

/** The files (and lines) in the accepted snapshot that support a statement. */
export function EvidenceList({ evidence }: { evidence: EvidenceRef[] }) {
  if (!evidence.length) return null
  return (
    <span className="faint" aria-label="Evidence">
      {evidence.map((ref, index) => (
        <span key={`${ref.path}:${ref.line ?? ''}:${index}`}>{index ? ', ' : ' '}<span className="mono">{ref.path}{ref.line ? `:${ref.line}` : ''}</span></span>
      ))}
    </span>
  )
}
