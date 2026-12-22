import { useState } from 'react'
import { Check, RotateCcw, X } from 'lucide-react'
import { describeError, useCancelRun, useEngineering, useEngineeringDecision } from '../../api/hooks'
import type { Engineering, Run } from '../../api/types'
import { Button } from '../../components/ui/Button'
import { Panel } from '../../components/ui/Page'
import { Banner, ErrorBanner, LoadingBlock } from '../../components/ui/States'

/** True for a run the Manager understood as a change to an imported project's snapshot (the only runs that have an engineering record). */
export const isEngineeringRun = (run: Run): boolean => run.analysis?.capability.route === 'engineer' || run.analysis?.capability.route === 'modify'

const PHASE: Record<Engineering['phase'], string> = {
  planned: 'Planned: nothing changed yet', changed: 'Changed a working copy', reviewed: 'Reviewed', tested: 'Changed, reviewed and tested',
  promoted: 'Promoted to the project workspace', rejected: 'Promotion rejected', rolled_back: 'Promotion rolled back', no_changes: 'Nothing to change',
  refused: 'Refused: nothing was changed', cancelled: 'Cancelled: nothing was changed', failed: 'The run failed: nothing can be promoted',
}
const ATTEMPT_OUTCOME: Record<Engineering['attempts'][number]['outcome'], string> = {
  accepted: 'accepted', rejected: 'refused by a check', malformed: 'not in the edit format', truncated: 'cut off (not applied)', model_error: 'model could not answer',
  deadline: 'time limit reached (not applied)', cancelled: 'cancelled (not applied)',
}
const TONE = { good: 'tag tag-accent', warn: 'tag tag-warn', none: 'tag' }

function Fact({ label, value, tone, children }: { label: string; value: string; tone: keyof typeof TONE; children?: string }) {
  return (
    <div className="eng-fact">
      <div className="label">{label}</div>
      <div><span className={TONE[tone]}>{value}</span></div>
      {children ? <p className="faint">{children}</p> : null}
    </div>
  )
}

/** Added and removed lines of a unified diff, coloured by what they are. Nothing here is computed: the text is the backend's. */
export function DiffView({ diff }: { diff: string }) {
  if (!diff) return <p className="faint">There is no diff.</p>
  return (
    <pre className="eng-diff" aria-label="Diff">
      {diff.split('\n').map((line, index) => {
        const kind = line.startsWith('+++') || line.startsWith('---') ? 'meta' : line.startsWith('@@') ? 'hunk' : line.startsWith('+') ? 'add' : line.startsWith('-') ? 'del' : 'ctx'
        return <span key={index} className={`eng-line eng-${kind}`}>{line + '\n'}</span>
      })}
    </pre>
  )
}

function Decision({ view, runId }: { view: Engineering; runId: string }) {
  const { decide, rollback } = useEngineeringDecision(runId)
  const [note, setNote] = useState('')
  const [ack, setAck] = useState(false)
  const promotion = view.promotion
  const error = decide.error ?? rollback.error
  if (promotion.state === 'approved') {
    return (
      <div className="stack">
        <Banner tone="ok" title="Promoted to the project workspace.">{promotion.files.length} file(s): {promotion.files.join(', ')}. The previous versions are kept, so this can be rolled back. The imported folder was not changed.</Banner>
        {error ? <ErrorBanner error={error} title="Could not roll back." /> : null}
        <div><Button size="sm" icon={<RotateCcw size={14} />} loading={rollback.isPending} onClick={() => rollback.mutate({ note })}>Roll back this promotion</Button></div>
      </div>
    )
  }
  if (view.plan_only) return <Banner tone="info" title="Nothing is promotable yet.">Approve the plan first; the Developer then changes a copy, and the Tester and Reviewer check it.</Banner>
  return (
    <div className="stack">
      {promotion.state === 'rejected' ? <Banner tone="info" title="You rejected promotion.">The project workspace is unchanged. You can still decide again.</Banner> : null}
      {promotion.state === 'rolled_back' ? <Banner tone="info" title="This promotion was rolled back.">The project workspace has its previous files.</Banner> : null}
      {!promotion.allowed ? <Banner tone="warn" title="This change cannot be promoted.">{promotion.blocked_reason ?? 'The evidence does not allow it.'}</Banner> : null}
      {promotion.allowed && promotion.needs_acknowledgement ? (
        <label className="row" style={{ gap: 8, alignItems: 'flex-start' }}>
          <input type="checkbox" checked={ack} onChange={(event) => setAck(event.target.checked)} />
          <span>I understand there is no passing test result for this change, and I want to promote it unverified.</span>
        </label>
      ) : null}
      {error ? <ErrorBanner error={error} title="The decision was refused." /> : null}
      {promotion.allowed ? (
        <>
          <label className="field"><span className="label">Note (optional)</span>
            <input className="input" value={note} maxLength={300} onChange={(event) => setNote(event.target.value)} aria-label="Note" />
          </label>
          <div className="row" style={{ gap: 8 }}>
            <Button variant="primary" size="sm" icon={<Check size={14} />} loading={decide.isPending} disabled={promotion.needs_acknowledgement && !ack}
              onClick={() => decide.mutate({ decision: 'approve', note, acknowledge_unverified: ack })}>Approve promotion</Button>
            <Button size="sm" icon={<X size={14} />} disabled={decide.isPending} onClick={() => decide.mutate({ decision: 'reject', note, acknowledge_unverified: false })}>Reject</Button>
          </div>
        </>
      ) : null}
    </div>
  )
}

function Body({ view, runId }: { view: Engineering; runId: string }) {
  const tests = view.tests
  const testTone = tests.state === 'passed' ? 'good' : tests.state === 'failed' ? 'warn' : 'none'
  const reviewTone = view.review.state === 'passed' ? 'good' : view.review.state === 'changes_requested' ? 'warn' : 'none'
  const implTone = view.implementation === 'complete' ? 'good' : view.implementation === 'not_started' ? 'none' : 'warn'
  const byModel = view.source === 'model'
  return (
    <div className="stack">
      {byModel ? (
        <Banner tone="info" title={`The edits are proposed by the code model${view.model ? ` ${view.model}` : ''}.`}>
          {view.model_note || 'AETHER checks paths, syntax, imports and scope, and the review and tests are the evidence; neither proves the change does what you asked.'}
        </Banner>
      ) : null}
      {view.implementation === 'refused' ? <Banner tone="warn" title="The change was refused.">Nothing was copied or changed. The reasons are listed below.</Banner> : null}
      {view.plan_only ? <Banner tone="info" title="This is a plan.">Nothing has been copied, changed or tested. These are the edits the Developer would make to a copy of your project's snapshot.</Banner> : null}
      <div className="eng-facts" aria-label="Implemented, tested, reviewed, promoted">
        <Fact label="Implemented" value={view.implementation.replace('_', ' ')} tone={implTone}>{view.statements[0]}</Fact>
        <Fact label="Tested" value={tests.state.replace('_', ' ')} tone={testTone}>{tests.executed ? `Ran in a ${tests.isolation}.` : tests.reason}</Fact>
        <Fact label="Reviewed" value={view.review.state.replace('_', ' ')} tone={reviewTone}>{view.review.state === 'not_run' ? 'Not reviewed yet.' : `${view.review.findings.length} finding(s), ${view.review.blocking} blocking.`}</Fact>
        <Fact label="Promoted" value={view.promotion.state.replace('_', ' ')} tone={view.promotion.state === 'approved' ? 'good' : 'none'}>{view.statements[3]}</Fact>
      </div>

      {view.unresolved.length > 0 ? <Banner tone="warn" title="Unresolved"><ul>{view.unresolved.map((line) => <li key={line}>{line}</li>)}</ul></Banner> : null}
      {view.corrections.length > 0 ? <Banner tone="info" title="Corrected after review"><ul>{view.corrections.map((line) => <li key={line}>{line}</li>)}</ul></Banner> : null}
      {view.diagnosis.length > 0 ? (
        <Banner tone="info" title="Debugger's diagnosis of the failing tests">
          <p className="faint">Read from the recorded test output and the working copy. Evidence, not proof: a function reached by following calls is a suspect.</p>
          <ul>
            {view.diagnosis.map((item) => (
              <li key={item.test}>
                {item.summary} <span className="faint">({item.confidence})</span>
                {item.excerpt ? <pre className="eng-excerpt">{item.excerpt}</pre> : null}
              </li>
            ))}
          </ul>
        </Banner>
      ) : null}

      {view.context_files.length > 0 ? (
        <div>
          <div className="label">Files shown to the model ({view.context_files.length})</div>
          <ul className="eng-files">
            {view.context_files.map((file) => <li key={file.path}><code>{file.path}</code> <span className="faint">{file.role}: {file.reasons.join('; ')}</span></li>)}
          </ul>
        </div>
      ) : null}

      {view.attempts.length > 0 ? (
        <div>
          <div className="label">Model attempts ({view.attempts.length})</div>
          <ul className="eng-findings">
            {view.attempts.map((attempt, i) => (
              <li key={i}><span className={attempt.outcome === 'accepted' ? 'tag tag-accent' : 'tag tag-warn'}>{ATTEMPT_OUTCOME[attempt.outcome]}</span> <strong>{attempt.stage.replace(/_/g, ' ')}, round {attempt.round}</strong>
                {attempt.problems.length > 0 ? <ul>{attempt.problems.map((problem, j) => <li key={j}>{problem}</li>)}</ul> : null}
                {attempt.excerpt ? <details><summary className="faint">What the model returned (a bounded excerpt, never applied)</summary><pre className="eng-output">{attempt.excerpt}</pre></details> : null}</li>
            ))}
          </ul>
        </div>
      ) : null}

      <div>
        <div className="label">Files {view.plan_only ? 'that would change' : 'changed'} ({view.changes.length})</div>
        {view.changes.length === 0 ? <p className="faint">No file changes.</p> : (
          <ul className="eng-files">
            {view.changes.map((change) => (
              <li key={change.path}>
                <code>{change.path}</code>{change.kind === 'created' ? <span className="tag tag-accent"> new file</span> : null} <span className="faint">{change.edits.length} edit(s): {[...new Set(change.edits.map((e) => e.rule.replace(/_/g, ' ')))].join(', ')}</span>
                {change.reverted ? <span className="tag tag-warn"> reverted after review</span> : null}
              </li>
            ))}
          </ul>
        )}
        {view.skipped.length > 0 ? <details><summary className="faint">{view.skipped.length} candidate(s) left alone</summary><ul className="faint">{view.skipped.map((s, i) => <li key={i}>{s.path}{s.line ? `:${s.line}` : ''} {s.reason}</li>)}</ul></details> : null}
      </div>

      <div><div className="label">Diff</div><DiffView diff={view.diff} /></div>

      {!view.plan_only ? (
        <div>
          <div className="label">Tests</div>
          <p>{tests.executed ? tests.reason : <><strong>Not run.</strong> {tests.reason}</>}</p>
          {tests.regressions.length > 0 ? <p><strong>New failures:</strong> {tests.regressions.join(', ')}</p> : null}
          {tests.preexisting.length > 0 ? <p className="faint">Already failing before the change: {tests.preexisting.join(', ')}</p> : null}
          {tests.fixed.length > 0 ? <p className="faint">Fixed by the change: {tests.fixed.join(', ')}</p> : null}
          {tests.output_tail ? <details><summary className="faint">Test output</summary><pre className="eng-output">{tests.output_tail}</pre></details> : null}
        </div>
      ) : null}

      {view.review.findings.length > 0 ? (
        <div>
          <div className="label">Review findings</div>
          <ul className="eng-findings">
            {view.review.findings.map((f, i) => (
              <li key={i}><span className={f.severity === 'minor' ? 'tag' : 'tag tag-warn'}>{f.severity}</span> <strong>{f.rule}</strong> {f.path ? <code>{f.path}{f.line ? `:${f.line}` : ''}</code> : null} {f.message}</li>
            ))}
          </ul>
        </div>
      ) : null}

      <div><div className="label">Promotion</div><Decision view={view} runId={runId} /></div>
    </div>
  )
}

/** Plan, diff, tests, review and the promotion decision of one engineering run. Everything shown is read from the run's record. */
export function EngineeringPanel({ run }: { run: Run }) {
  const runId = run.run_id ?? ''
  const live = Boolean(run.active_job) || run.status === 'running'
  const query = useEngineering(runId, isEngineeringRun(run), live)
  const cancel = useCancelRun(runId)
  if (!isEngineeringRun(run)) return null
  return (
    <div id="engineering">
      <Panel title="Engineering change" actions={query.data ? <span className="tag">{PHASE[query.data.phase]}</span> : undefined}>
        {live ? (
          <div className="eng-stop" role="group" aria-label="Stop this run">
            <button type="button" className="btn" disabled={cancel.isPending || cancel.isSuccess} onClick={() => cancel.mutate()}>
              {cancel.isSuccess ? 'Stop requested' : cancel.isPending ? 'Stopping' : 'Stop this run'}
            </button>
            <span className="faint">Cuts off the model call in progress and discards its unfinished answer. Nothing more is applied, tested or promoted; the project is not changed.</span>
            {cancel.isError ? <span role="alert" className="faint">{describeError(cancel.error)}</span> : null}
          </div>
        ) : null}
        {query.isPending ? <LoadingBlock rows={4} label="Loading the engineering record" />
          : query.isError ? <ErrorBanner error={query.error} onRetry={() => void query.refetch()} title="Could not load the engineering record." />
          : <Body view={query.data} runId={runId} />}
      </Panel>
    </div>
  )
}
