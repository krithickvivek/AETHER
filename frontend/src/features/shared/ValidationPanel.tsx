import { Banner } from '../../components/ui/States'
import { StatusChip } from '../../components/ui/Status'
import type { Generation } from '../../api/types'

/** What was checked when the files were generated, and what was rejected on the way. */
export function ValidationPanel({ generation }: { generation: Generation }) {
  const validation = generation.validation
  const strategy = generation.strategy ?? ''
  return (
    <div className="stack" style={{ gap: 12 }}>
      {generation.fell_back_to_template ? (
        <Banner tone="warn" title="Generation failed, so a tested template was built instead.">
          The language model's files did not pass validation. Nothing from that attempt was written. The files below come from the template.
        </Banner>
      ) : null}
      <dl className="kv">
        <dt>Built by</dt><dd>{strategy.startsWith('template') ? 'A tested template' : strategy === 'generated' ? 'The local language model' : '–'}</dd>
        {generation.requested ? <><dt>You chose</dt><dd>{generation.requested === 'generated' ? 'Generate with the local model' : 'Build a tested template'}</dd></> : null}
        {validation ? (
          <>
            <dt>Validation</dt>
            <dd><StatusChip status={validation.status === 'passed' ? 'done' : 'failed'} label={validation.status === 'passed' ? 'Passed' : 'Failed'} /></dd>
            <dt>Model</dt><dd className="mono">{validation.model}</dd>
            {validation.files_checked !== null ? <><dt>Files checked</dt><dd>{validation.files_checked}</dd></> : null}
            {validation.consistency ? <><dt>Cross-file imports</dt><dd>{validation.consistency}</dd></> : null}
            {validation.model_calls !== null ? <><dt>Model calls</dt><dd>{validation.model_calls}</dd></> : null}
            {validation.tokens_per_second !== null ? <><dt>Speed</dt><dd>{validation.tokens_per_second} tokens/s</dd></> : null}
          </>
        ) : null}
      </dl>
      {validation && validation.problems.length > 0 ? (
        <div className="stack" style={{ gap: 4 }}>
          <div className="label">Why generation failed</div>
          <ul className="muted" style={{ display: 'grid', gap: 2 }}>{validation.problems.map((problem) => <li key={problem}>· {problem}</li>)}</ul>
        </div>
      ) : null}
      {validation && validation.rejected_attempts.length > 0 ? (
        <div className="stack" style={{ gap: 4 }}>
          <div className="label">Rejected attempts ({validation.rejected_attempts.length})</div>
          <ul className="muted" style={{ display: 'grid', gap: 2 }}>
            {validation.rejected_attempts.map((attempt, index) => <li key={`${attempt.path}-${index}`}><span className="mono">{attempt.path}</span>: {attempt.reason}</li>)}
          </ul>
        </div>
      ) : null}
      <p className="faint">Validation is static: syntax, forbidden calls and imports between files. Generated code has not been run. Review it before you use it.</p>
    </div>
  )
}
