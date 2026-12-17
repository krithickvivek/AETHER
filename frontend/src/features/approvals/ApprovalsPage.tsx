import { Check, ShieldAlert, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { useApprove, useCheckpoint, useModels, useReject, useRun, useVerification } from '../../api/hooks'
import type { Checkpoint, Run, Strategy } from '../../api/types'
import { useRunGroups } from '../../app/derived'
import { Button } from '../../components/ui/Button'
import { Dialog } from '../../components/ui/Dialog'
import { PageHead, Panel } from '../../components/ui/Page'
import { Banner, EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { StatusChip } from '../../components/ui/Status'
import { formatRelative, labelOf, truncate } from '../../lib/format'
import { useJobTracker } from '../../lib/jobTracker'
import { useNotice } from '../../lib/notices'
import { ArchitecturePanel } from '../shared/ArchitecturePanel'
import { UnderstandingPanel } from '../shared/UnderstandingPanel'
import { Features, PlanPanel } from '../shared/PlanPanel'
import { JobPanel } from '../shared/JobPanel'
import { EngineeringPanel, isEngineeringRun } from '../shared/EngineeringPanel'

/** What a refused decision means, in words. The API's own message is kept as the detail. */
export function decisionErrorText(error: unknown): { title: string; message: string } {
  if (error instanceof ApiError) {
    const titles: Record<string, string> = {
      run_busy: 'Someone else is working on this run.',
      not_waiting_for_approval: 'This plan was already decided.',
      no_template_fits: 'No template fits this requirement.',
      override_not_acknowledged: 'Please acknowledge the override first.',
      invalid_override: 'That template cannot be chosen.',
      invalid_strategy: 'This run cannot be generated.',
      demonstration_unavailable: 'The demonstration is not available here.',
      planner_busy: 'The local AI is busy.',
      too_many_jobs: 'AETHER is busy.',
      shutting_down: 'The API is stopping.',
      writes_disabled: 'The API is read-only.',
      run_unreadable: 'The saved run could not be read.',
      run_not_found: 'This run no longer exists.',
    }
    return { title: titles[error.code] ?? (error.unreachable ? 'Cannot reach the API.' : 'The decision was not accepted.'), message: error.message }
  }
  return { title: 'The decision was not accepted.', message: error instanceof Error ? error.message : 'Unknown error.' }
}

function Fit({ checkpoint }: { checkpoint: Checkpoint }) {
  const { fit, template } = checkpoint
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div className="spread">
        <div>
          <div className="label">Template</div>
          <h2 style={{ marginTop: 4 }}>{template ? template.title : 'No template selected'}</h2>
          {template ? <p className="muted" style={{ marginTop: 2 }}>{template.kind} · {template.description}</p> : null}
        </div>
        {fit ? <StatusChip status={fit.badge.tone} label={fit.badge.label} /> : null}
      </div>
      {fit ? (
        <>
          <p className="muted">{fit.reason}</p>
          {fit.evidence.length > 0 ? <div className="features" aria-label="What matched"><span className="label" style={{ alignSelf: 'center', marginRight: 4 }}>Matched on</span>{fit.evidence.map((line) => <span className="tag" key={line}>{line}</span>)}</div> : null}
          {fit.supported.length > 0 || fit.unsupported.length > 0 ? (
            <div className="features">
              {fit.supported.map((f) => <span className="tag tag-accent" key={f.key}>{f.label}</span>)}
              {fit.unsupported.map((f) => <span className="tag tag-warn" key={f.key}>Not built: {f.label}</span>)}
            </div>
          ) : null}
          {fit.hints.length > 0 ? <ul className="faint" style={{ display: 'grid', gap: 2 }}>{fit.hints.map((line) => <li key={line}>Hint: {line}</li>)}</ul> : null}
        </>
      ) : null}
      {checkpoint.uncovered_steps.length > 0 ? (
        <Banner tone="warn">No generated file carries out plan step{checkpoint.uncovered_steps.length > 1 ? 's' : ''} {checkpoint.uncovered_steps.join(', ')}.</Banner>
      ) : null}
    </div>
  )
}

function PlannedFiles({ checkpoint }: { checkpoint: Checkpoint }) {
  if (checkpoint.planned_files.length === 0) return <EmptyState title="No files would be written">Without a template, the Developer builds nothing.</EmptyState>
  return (
    <div className="table-scroll">
      <table className="table">
        <thead><tr><th>File that would be written</th><th>Plan steps</th></tr></thead>
        <tbody>
          {checkpoint.planned_files.map((file) => (
            <tr key={file.path}><td className="mono">{file.path}</td><td className="muted">{file.covers.length ? file.covers.join(', ') : '–'}</td></tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Review({ run }: { run: Run }) {
  const runId = run.run_id ?? ''
  const navigate = useNavigate()
  const notice = useNotice()
  const tracker = useJobTracker()
  const [note, setNote] = useState('')
  const [overrideKey, setOverrideKey] = useState<string>('')
  const [acknowledged, setAcknowledged] = useState(false)
  const [rejecting, setRejecting] = useState(false)
  const [choice, setChoice] = useState<Strategy | null>(null)
  const [demonstrate, setDemonstrate] = useState(false)
  const verification = useVerification()
  const checkpoint = useCheckpoint(runId, overrideKey || null)
  const approve = useApprove(runId)
  const models = useModels(Boolean(run.architecture))
  const reject = useReject(runId)
  const actions = run.actions
  const resume = run.approval_pending_resume
  const busy = Boolean(run.active_job)

  const offer = checkpoint.data?.generation ?? null
  const strategy: Strategy | null = offer ? (choice ?? offer.recommended) : null
  const demoPossible = !resume && !overrideKey && strategy !== 'generated' && !run.architecture
  const verificationOn = verification.data !== undefined && verification.data.value !== 'off'
  const demoOn = demonstrate && demoPossible && verificationOn

  function startApproval(withOverride: boolean) {
    approve.mutate(
      resume ? {} : { note, ...(withOverride ? { override: overrideKey, acknowledged: true } : strategy ? { strategy } : {}), ...(demoOn && !withOverride ? { demonstration: 'correction_loop' as const } : {}) },
      {
        onSuccess: (accepted) => {
          tracker.track({ jobId: accepted.job.job_id, kind: 'approve', runId, label: truncate(run.requirement, 48) })
          notice('success', resume ? 'Resuming the Developer.' : strategy === 'generated' ? 'Approved. The local model is generating the files.' : 'Approved. The Developer is writing the files.')
          navigate(`/execution/${runId}?job=${accepted.job.job_id}`)
        },
      },
    )
  }

  function confirmReject() {
    reject.mutate({ note }, {
      onSuccess: () => { setRejecting(false); notice('success', 'Plan rejected. Nothing was built.') },
      onError: () => setRejecting(false),
    })
  }

  const decided = run.status !== 'awaiting_approval'
  const failure = approve.isError ? decisionErrorText(approve.error) : reject.isError ? decisionErrorText(reject.error) : null

  return (
    <div className="stack">
      <Panel>
        <div className="stack" style={{ gap: 10 }}>
          <div className="spread"><h2 style={{ fontSize: 16 }}>{truncate(run.requirement, 160)}</h2><StatusChip variant="decision" status={resume ? 'awaiting_approval' : run.status} label={resume ? 'Approved, not finished' : undefined} /></div>
          <Features run={run} />
          <span className="faint mono">run {runId} · {formatRelative(run.started_at)}</span>
        </div>
      </Panel>

      {decided && !resume ? (
        <Banner tone={run.status === 'completed' ? 'ok' : run.status === 'failed' ? 'error' : 'info'} title={`This plan is ${labelOf(run.status).toLowerCase()}.`}
          action={<Link className="btn btn-sm" to={run.status === 'cancelled' ? `/planning/${runId}` : `/execution/${runId}`}>{run.status === 'cancelled' ? 'View plan' : 'Open execution'}</Link>}>
          {run.approvals.length ? `Decision recorded: ${run.approvals.map((a) => `${a.decision}${a.note ? ` (“${a.note}”)` : ''}`).join(', ')}.` : 'It is no longer waiting for a decision.'}
        </Banner>
      ) : null}

      {busy && run.active_job ? <Panel title="Job running"><JobPanel jobId={run.active_job.job_id} /></Panel> : null}

      {run.analysis ? <Panel title="How AETHER understood this"><UnderstandingPanel analysis={run.analysis} /></Panel> : null}
      {run.architecture ? (
        <Panel title="Architecture">
          <ArchitecturePanel architecture={run.architecture} />
        </Panel>
      ) : null}
      {isEngineeringRun(run) ? <EngineeringPanel run={run} /> : (
        <Panel title="Template and fit">
          {checkpoint.isPending ? <LoadingBlock rows={4} /> : checkpoint.isError ? <ErrorBanner error={checkpoint.error} onRetry={() => void checkpoint.refetch()} /> : <Fit checkpoint={checkpoint.data} />}
        </Panel>
      )}
      {!isEngineeringRun(run) && (!run.architecture || checkpoint.data?.template) ? (
        <Panel title="Files the Developer would write" flush>
          {checkpoint.data ? <PlannedFiles checkpoint={checkpoint.data} /> : <LoadingBlock rows={3} />}
        </Panel>
      ) : null}
      <details className="panel">
        <summary className="panel-head" style={{ cursor: 'pointer', listStyle: 'none' }}><span className="label">Plan ({run.plan?.steps.length ?? 0} steps)</span><span className="faint">Show</span></summary>
        <PlanPanel run={run} />
      </details>

      {!decided ? (
        <Panel title="Why you are being asked" className="approval-brief">
          <div className="approval-grid">
            <div><strong>Why</strong><p>Checkpoint A: AETHER never writes project files until you have reviewed the plan.</p></div>
            <div><strong>Produced by</strong><p>The Manager read your requirement and the Planner built this plan.</p></div>
            <div><strong>If you approve</strong><p>The Developer writes the files shown below into the run's own workspace.</p></div>
            <div><strong>If you reject</strong><p>The run is cancelled and nothing is built. Your decision and note stay on record.</p></div>
          </div>
        </Panel>
      ) : null}
      {!decided || resume ? (
        <Panel title={resume ? 'Resume' : 'Your decision'} className={decided ? '' : 'panel-decision'}>
          <div className="stack">
            {resume ? <Banner tone="info" title="The approval is already recorded.">The Developer did not finish (for example the server stopped). Resuming continues without recording a second approval.</Banner> : null}
            {!resume ? (
              <div className="field">
                <label className="field-label" htmlFor="note">Note <span className="faint">(optional, kept with the decision)</span></label>
                <textarea id="note" className="textarea" style={{ minHeight: 76 }} maxLength={500} value={note} onChange={(event) => setNote(event.target.value)} />
              </div>
            ) : null}

            {offer && !resume ? (
              <div className="field">
                <span className="field-label" id="strategy-label">How should the files be built?</span>
                <div className="segmented" role="group" aria-labelledby="strategy-label">
                  <button type="button" aria-pressed={strategy === 'template'} disabled={!offer.template_fits} onClick={() => setChoice('template')}>Tested template</button>
                  <button type="button" aria-pressed={strategy === 'generated'} onClick={() => setChoice('generated')}>Generate with local AI</button>
                </div>
                {!offer.template_fits ? <span className="field-hint">No tested template clearly fits this requirement, so the files would be generated from the architecture above.</span> : null}
                {strategy === 'generated' ? (
                  <>
                    <span className="field-hint">The model writes {offer.file_count} files one at a time. Each is checked (syntax, forbidden calls, imports between files) before anything is saved; if any check fails, nothing is written{offer.template_fits ? ' and the tested template is built instead' : ' and the run fails with the reason'}.</span>
                    {models.data && !models.data.code_ready ? <Banner tone="warn" title="The code model is not ready.">{models.data.code_message}</Banner> : null}
                  </>
                ) : null}
              </div>
            ) : null}

            {demoPossible ? (
              <div className="field">
                <label className="row" htmlFor="demonstrate" style={{ gap: 8 }}>
                  <input id="demonstrate" type="checkbox" checked={demonstrate && verificationOn} disabled={!verificationOn} onChange={(event) => setDemonstrate(event.target.checked)} />
                  <span>Demonstrate the correction loop <span className="faint">(optional)</span></span>
                </label>
                <span className="field-hint">
                  {verificationOn
                    ? 'A real run with one fault introduced on purpose: the Reviewer finds it, asks the Developer directly to correct it, and re-reviews. The run is marked as a demonstration.'
                    : 'Needs verification. Turn it on in Settings to use this.'}
                </span>
              </div>
            ) : null}

            {actions.disabled_reason && !actions.can_approve ? <Banner tone="warn" title="Approval is unavailable.">{actions.disabled_reason}</Banner> : null}
            {failure ? <Banner tone="error" title={failure.title}>{failure.message}</Banner> : null}

            <div className="row">
              <Button variant="primary" icon={<Check size={15} />} disabled={!actions.can_approve || busy} loading={approve.isPending && !overrideKey} onClick={() => startApproval(false)}>
                {resume ? 'Resume generation' : isEngineeringRun(run) ? 'Approve and change a copy' : strategy === 'generated' ? 'Approve and generate with AI' : 'Approve and generate files'}
              </Button>
              {!resume ? (
                <Button variant="danger" icon={<X size={15} />} disabled={!actions.can_reject || busy} onClick={() => setRejecting(true)}>Reject plan</Button>
              ) : null}
            </div>

            {actions.can_override && !resume && checkpoint.data ? (
              <div className="stack" style={{ borderTop: '1px solid var(--line-strong)', paddingTop: 16 }}>
                <div className="row"><ShieldAlert size={16} color="var(--wait)" /><h3>Override: build a template anyway</h3></div>
                <p className="muted">AETHER did not choose a template because none clearly fits. An override builds a tested template exactly as it is. It is not adapted to your requirement.</p>
                <div className="field">
                  <label className="field-label" htmlFor="override">Template</label>
                  <select id="override" className="select" value={overrideKey} onChange={(event) => { setOverrideKey(event.target.value); setAcknowledged(false) }}>
                    <option value="">Choose a template…</option>
                    {checkpoint.data.candidates.map((candidate) => <option key={candidate.key} value={candidate.key}>{candidate.title}</option>)}
                  </select>
                </div>
                {checkpoint.data.override ? <ul className="muted" style={{ display: 'grid', gap: 3 }}>{checkpoint.data.override.consequences.map((line) => <li key={line}>· {line}</li>)}</ul> : null}
                <label className="check">
                  <input type="checkbox" checked={acknowledged} disabled={!overrideKey} onChange={(event) => setAcknowledged(event.target.checked)} />
                  <span>I understand these consequences and want to build this template anyway.</span>
                </label>
                <div><Button variant="danger" disabled={!overrideKey || !acknowledged || busy} loading={approve.isPending && Boolean(overrideKey)} onClick={() => startApproval(true)}>Override and approve</Button></div>
              </div>
            ) : null}
          </div>
        </Panel>
      ) : null}

      <Dialog open={rejecting} title="Reject this plan?" onClose={() => setRejecting(false)}
        footer={<><Button variant="ghost" onClick={() => setRejecting(false)}>Keep reviewing</Button><Button variant="danger-solid" loading={reject.isPending} onClick={confirmReject}>Reject plan</Button></>}>
        <p className="muted">The run will be cancelled and nothing will be generated. {note ? 'Your decision and note stay on record.' : 'Your decision stays on record.'}</p>
        {note ? <p className="mono muted">“{truncate(note, 160)}”</p> : null}
      </Dialog>
    </div>
  )
}

export function ApprovalsPage() {
  const { runId } = useParams()
  const navigate = useNavigate()
  const { query, pending } = useRunGroups()
  const run = useRun(runId)

  useEffect(() => {
    const first = pending[0]?.run_id
    if (!runId && first) navigate(`/approvals/${first}`, { replace: true })
  }, [runId, pending, navigate])

  return (
    <div className="stack" style={{ gap: 28 }}>
      <PageHead title="Approvals" subtitle="Nothing is built until you approve. Review the plan and the template the Developer would use, then decide." />
      <div className="grid-split">
        <Panel title={`Waiting (${pending.length})`} flush>
          {query.isPending ? <LoadingBlock rows={3} /> : query.isError ? <div style={{ padding: 16 }}><ErrorBanner error={query.error} onRetry={() => void query.refetch()} /></div> : pending.length === 0 ? (
            <EmptyState title="You're all caught up." action={<Link className="btn btn-sm" to="/planning">Start a New Project</Link>}>No approvals are waiting for you. New plans stop here for your decision.</EmptyState>
          ) : (
            <div className="divided">
              {pending.map((entry) => (
                <Link key={entry.entry_id} to={`/approvals/${entry.run_id}`} className={`list-row${entry.run_id === runId ? ' is-selected' : ''}`}>
                  <span className="list-row-title">{truncate(entry.requirement, 60)}</span>
                  <span className="list-row-meta"><span>{formatRelative(entry.started_at)}</span><span>{entry.step_count} steps</span></span>
                </Link>
              ))}
            </div>
          )}
        </Panel>

        <div>
          {!runId ? (
            <Panel><EmptyState title="Select a plan to review">Choose a waiting plan on the left.</EmptyState></Panel>
          ) : run.isPending ? <Panel><LoadingBlock rows={6} label="Loading run" /></Panel>
          : run.isError ? <ErrorBanner error={run.error} onRetry={() => void run.refetch()} title="Could not load this run." />
          : <Review key={runId} run={run.data} />}
        </div>
      </div>
    </div>
  )
}
