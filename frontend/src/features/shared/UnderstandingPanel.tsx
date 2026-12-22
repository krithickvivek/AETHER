import { Banner } from '../../components/ui/States'
import type { Analysis } from '../../api/types'

const INTENT_LABEL: Record<string, string> = {
  build_new: 'Build something new',
  extend_existing: 'Change existing work',
  fix_defect: 'Fix a problem',
  review: 'Review existing work',
  explain: 'Explain',
  design_only: 'Produce a design',
  status_question: 'Question about progress',
  unclear: 'Not clear',
  out_of_scope: 'Not a software request',
}

const ROUTE_LABEL: Record<string, string> = { template: 'a tested template', generate: 'the local code model', inspect: 'a snapshot of existing code', engineer: 'an isolated copy of your project, which is tested, reviewed and promoted only if you approve', modify: 'the local code model, on an isolated copy of your project that is checked, tested, reviewed and promoted only if you approve' }

/** What AETHER understood the request to be, why it read it that way, and whether it can actually do it (before anything is approved). */
export function UnderstandingPanel({ analysis }: { analysis: Analysis }) {
  const cap = analysis.capability
  const percent = Math.round(analysis.confidence * 100)
  return (
    <div className="stack" style={{ gap: 12 }} aria-label="How AETHER understood this request">
      <div className="row" style={{ flexWrap: 'wrap' }}>
        <span className="tag tag-accent">{INTENT_LABEL[analysis.intent] ?? analysis.intent}</span>
        <span className="tag" title="How sure the analysis is, from its evidence">{percent}% sure</span>
        {analysis.artifacts.map((artifact) => <span className="tag" key={artifact}>{artifact}</span>)}
        {analysis.source === 'model' ? <span className="tag" title="Read by a local model; it needs your confirmation">model's reading</span> : null}
        {analysis.follow_up.decision === 'continue' ? <span className="tag">continues an existing project</span> : null}
      </div>

      {analysis.evidence.length > 0 ? (
        <ul className="plain-list">{analysis.evidence.map((line) => <li key={line} className="muted">{line}</li>)}</ul>
      ) : null}

      {analysis.snapshot ? (
        <p className="faint">Tied to project <span className="mono">{analysis.snapshot.project_id}</span>, snapshot <span className="mono">{analysis.snapshot.snapshot_id}</span> (manifest <span className="mono">{analysis.snapshot.manifest_hash.slice(0, 12)}</span>).</p>
      ) : null}

      {cap.executable ? (
        <p className="muted">AETHER can do this using {ROUTE_LABEL[cap.route ?? ''] ?? 'an available route'}.</p>
      ) : cap.answerable ? (
        <Banner tone="info" title="AETHER answers this from the project's snapshot.">
          Nothing is built or changed, so there is nothing to approve. The answer below comes from static inspection of the accepted snapshot, not from your original folder.
        </Banner>
      ) : (
        <Banner tone="warn" title="AETHER cannot do this yet.">
          {cap.limitation}
          {cap.next_steps.length > 0 ? <ul className="plain-list">{cap.next_steps.map((step) => <li key={step}>{step}</li>)}</ul> : null}
        </Banner>
      )}

      {cap.caveats.map((caveat) => <Banner key={caveat} tone="info">{caveat}</Banner>)}

      {analysis.assumptions.length > 0 ? (
        <div className="stack" style={{ gap: 4 }}>
          <span className="field-hint">Assumptions</span>
          <ul className="plain-list">{analysis.assumptions.map((item) => <li key={item} className="muted">{item}</li>)}</ul>
        </div>
      ) : null}

      {analysis.open_questions.length > 0 ? (
        <div className="stack" style={{ gap: 4 }}>
          <span className="field-hint">Questions</span>
          <ul className="plain-list">{analysis.open_questions.map((q) => <li key={q.question}>{q.question} <span className="faint">{q.why}</span></li>)}</ul>
        </div>
      ) : null}

      <details>
        <summary className="faint" style={{ cursor: 'pointer' }}>Routes considered</summary>
        <ul className="plain-list">
          {cap.routes.map((route) => (
            <li key={route.key}><strong>{route.label}</strong>: {route.available ? 'available' : 'not available'}. <span className="muted">{route.reason}</span></li>
          ))}
        </ul>
      </details>
    </div>
  )
}
