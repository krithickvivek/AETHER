import { useSnapshotContext } from '../../api/hooks'
import { Banner, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { BasisTag, EvidenceList, LabelTag } from './Evidence'

/** What AETHER used to answer a request about an imported project: the accepted snapshot this run is tied to, and nothing else. */
export function SnapshotContextPanel({ runId }: { runId: string }) {
  const context = useSnapshotContext(runId)
  if (context.isPending) return <LoadingBlock rows={3} label="Reading the project's snapshot" />
  if (context.isError) return <ErrorBanner error={context.error} onRetry={() => void context.refetch()} title="The project's snapshot could not be used." />
  const data = context.data
  return (
    <div className="stack" style={{ gap: 12 }} aria-label="Answer from the project snapshot">
      <div className="row" style={{ flexWrap: 'wrap' }}>
        <span className="tag" title="Project">project <span className="mono">{data.project_id}</span></span>
        <span className="tag" title="Snapshot">snapshot <span className="mono">{data.snapshot_id}</span></span>
        <span className="tag" title="SHA-256 of the snapshot's file list">manifest <span className="mono">{data.manifest_hash.slice(0, 12)}</span></span>
        <span className={`tag ${data.integrity.ok ? 'tag-accent' : ''}`}>{data.integrity.ok ? `integrity verified (${data.integrity.checked} files)` : 'integrity problem'}</span>
      </div>
      <p className="faint">{data.source}.</p>
      {data.answer ? (
        <div className="stack" style={{ gap: 12 }}>
          <h4>{data.answer.title}</h4>
          {data.answer.sections.map((section) => (
            <div key={section.heading}>
              <div className="label">{section.heading}</div>
              <ul className="plain-list">
                {section.items.map((item, index) => <li key={`${item.text}:${index}`}>{item.text} {item.label ? <LabelTag label={item.label} /> : <BasisTag basis={item.basis} />}<EvidenceList evidence={item.evidence} /></li>)}
              </ul>
            </div>
          ))}
        </div>
      ) : (
        <Banner tone="warn" title="AETHER has not carried this out.">
          {data.limitations[0]}
        </Banner>
      )}
      {data.relevant_files.length ? (
        <div>
          <div className="label">Files in the snapshot most relevant to your request</div>
          <ul className="plain-list">{data.relevant_files.map((f) => <li key={f.path}><span className="mono">{f.path}</span> <span className="faint">{f.why}</span></li>)}</ul>
        </div>
      ) : null}
      {data.limitations.length > (data.answer ? 0 : 1) ? (
        <details>
          <summary className="faint" style={{ cursor: 'pointer' }}>What this does not know</summary>
          <ul className="plain-list">{data.limitations.slice(data.answer ? 0 : 1).map((line) => <li key={line} className="muted">{line}</li>)}</ul>
        </details>
      ) : null}
    </div>
  )
}
