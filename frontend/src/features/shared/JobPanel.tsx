import { useEffect } from 'react'
import { ApiError } from '../../api/client'
import { useJob } from '../../api/hooks'
import { isTerminal } from '../../api/types'
import { AgentLoader } from '../../components/ui/AgentLoader'
import { Banner, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { ProgressStrip, StatusChip } from '../../components/ui/Status'
import { formatDuration, labelOf, parseTime, plural, toneOf } from '../../lib/format'
import { useNow } from '../../lib/useNow'

interface Props {
  jobId: string
  /** Called once when the job has ended, with its final state. */
  onSettled?: (state: string) => void
  /** After this many seconds a running job gets a "taking longer than usual" note (the AI planner is slow by nature). */
  slowAfterSeconds?: number
}

const KIND_LABEL = { plan: 'Planning', approve: 'Developer' } as const

/** How far along a job is, from what the job itself reports: file by file while code is generated, otherwise by steps. */
function jobProgress(progress: { steps: { status: string }[]; generation?: { number: number | null; total: number | null } | null }) {
  const g = progress.generation
  if (g && g.total) return { done: Math.min(g.number ?? 0, g.total), total: g.total, unit: 'files', percent: (Math.min(g.number ?? 0, g.total) / g.total) * 100 }
  const total = progress.steps.length || 1
  const finished = progress.steps.filter((step) => toneOf(step.status) === 'done').length
  const active = progress.steps.filter((step) => toneOf(step.status) === 'active').length
  return { done: finished, total, unit: 'steps', percent: ((finished + active * 0.5) / total) * 100 }
}

/** A background job, polled until it ends. Shows only what the job endpoint reports. */
export function JobPanel({ jobId, onSettled, slowAfterSeconds = 45 }: Props) {
  const job = useJob(jobId)
  const state = job.data?.state
  const finished = state ? isTerminal(state) : false
  const now = useNow(1000, !finished)

  useEffect(() => {
    if (state && isTerminal(state)) onSettled?.(state)
  }, [state, onSettled])

  if (job.isPending) return <LoadingBlock rows={2} label="Loading job" />
  if (job.isError) {
    const unknown = job.error instanceof ApiError && job.error.code === 'job_not_found'
    return unknown ? (
      <Banner tone="warn" title="This job is no longer known to the server.">
        Jobs are kept in memory only, so the API may have restarted. Check the run itself for what was saved.
      </Banner>
    ) : (
      <ErrorBanner error={job.error} onRetry={() => void job.refetch()} />
    )
  }

  const data = job.data
  const started = parseTime(data.started_at ?? data.created_at)
  const elapsedMs = data.duration_ms ?? (started ? Math.max(0, now - started.getTime()) : null)
  const slow = !finished && elapsedMs !== null && elapsedMs > slowAfterSeconds * 1000

  return (
    <div className="stack" aria-live="polite">
      <div className="spread">
        <div className="row">
          <strong>{KIND_LABEL[data.kind]}</strong>
          <StatusChip status={data.state} />
          <span className="faint">{finished ? `took ${formatDuration(data.duration_ms)}` : `running for ${formatDuration(elapsedMs)}`}</span>
        </div>
        <span className="faint mono">job {data.job_id.slice(0, 8)}</span>
      </div>
      {finished ? <ProgressStrip steps={data.progress.steps} /> : (() => {
        const p = jobProgress(data.progress)
        const last = data.progress.last_event
        return <AgentLoader title={KIND_LABEL[data.kind]} detail={last ? `${last.agent} · ${last.action}` : 'Starting'} percent={p.percent} done={p.done} total={p.total} unit={p.unit} />
      })()}
      {data.progress.generation && data.progress.generation.total ? (
        <div className="stack" style={{ gap: 4 }} aria-label="Generation progress">
          <progress max={data.progress.generation.total} value={Math.min(data.progress.generation.number ?? 0, data.progress.generation.total)} style={{ width: '100%' }} />
          <span className="muted">{data.progress.generation.detail}</span>
        </div>
      ) : null}
      {finished && data.progress.last_event ? (
        <div className="muted">
          Latest: <strong style={{ color: 'var(--text)' }}>{data.progress.last_event.agent}</strong> · {data.progress.last_event.action}{' '}
          <span className="faint">({labelOf(data.progress.last_event.status).toLowerCase()})</span>
        </div>
      ) : null}
      {slow ? (
        <Banner tone="info" title="Taking longer than usual.">
          The job keeps running on the server, so you can leave this page and come back. The local AI planner can need a few minutes.
        </Banner>
      ) : null}
      {data.state === 'failed' || data.state === 'interrupted' ? (
        <Banner tone="error" title={data.state === 'interrupted' ? 'The job was interrupted.' : 'The job failed.'}>
          {data.error?.message ?? 'No further detail is available.'}
        </Banner>
      ) : null}
      {data.state === 'succeeded' && data.result ? (
        <div className="row">
          <StatusChip status={data.result.run_status} />
          {data.result.files_count !== null ? <span className="muted">{plural(data.result.files_count, 'file')} generated</span> : null}
          {data.result.warnings.map((warning) => <span key={warning} className="tag tag-warn">{warning.replace(/_/g, ' ')}</span>)}
        </div>
      ) : null}
    </div>
  )
}
