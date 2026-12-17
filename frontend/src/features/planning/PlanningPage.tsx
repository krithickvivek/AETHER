import { ArrowRight, Download, Sparkles } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api, ApiError } from '../../api/client'
import { useConfig, useCreateRun, useJob, useModels, useOllamaStatus, useRun } from '../../api/hooks'
import { Button } from '../../components/ui/Button'
import { PageHead, Panel } from '../../components/ui/Page'
import { Banner, EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { StatusChip } from '../../components/ui/Status'
import { truncate } from '../../lib/format'
import { useJobTracker } from '../../lib/jobTracker'
import { ArchitecturePanel } from '../shared/ArchitecturePanel'
import { SnapshotContextPanel } from '../shared/SnapshotContextPanel'
import { UnderstandingPanel } from '../shared/UnderstandingPanel'
import { Features, PlanPanel } from '../shared/PlanPanel'
import { JobPanel } from '../shared/JobPanel'

const DRAFT_KEY = 'aether.requirementDraft'

function loadDraft(): string {
  try {
    return sessionStorage.getItem(DRAFT_KEY) ?? ''
  } catch {
    return ''
  }
}

/** The reason a submission was refused, in words a person can act on. */
export function submitErrorText(error: unknown): { title: string; message: string } {
  if (error instanceof ApiError) {
    switch (error.code) {
      case 'too_many_jobs': return { title: 'AETHER is busy.', message: 'Two jobs are already running. Try again in a moment.' }
      case 'planner_busy': return { title: 'The local AI is busy.', message: 'Wait for the running AI job to finish, or choose the rule-based planner and a template build.' }
      case 'generation_unavailable': return { title: 'Generation is not configured.', message: 'The code model settings (AETHER_CODE_*) are not valid. Build from a template instead, or fix the settings.' }
      case 'shutting_down': return { title: 'The API is stopping.', message: 'Start it again, then retry.' }
      case 'writes_disabled': return { title: 'The API is read-only.', message: 'It was started with --read-only, so it cannot start new plans.' }
      case 'runs_folder_invalid': return { title: 'Projects cannot be saved.', message: 'The runs folder is not usable. Check AETHER_RUNS_DIR.' }
      case 'out_of_scope': return { title: 'That is not a software request.', message: 'AETHER only does software engineering (build, change, fix, review or explain code). Nothing was started.' }
      case 'clarification_needed': {
        const questions = (error.details as { questions?: string[] } | null)?.questions ?? []
        return { title: 'AETHER could not tell what you want done.', message: `Nothing was started. ${questions.join(' ')} Say what to build, fix, review or explain, and what it should do.`.trim() }
      }
      case 'invalid_request': return { title: 'That requirement was not accepted.', message: 'It may be empty or too long.' }
      case 'origin_not_allowed':
      case 'origin_required': return { title: 'The API refused this page.', message: 'Start the API with: python -m aether_api --dev' }
      default: return { title: error.unreachable ? 'Cannot reach the API.' : 'The plan could not be started.', message: error.message }
    }
  }
  return { title: 'The plan could not be started.', message: error instanceof Error ? error.message : 'Unknown error.' }
}

export interface ProjectCandidate { project_id: string; name: string; score: number }

/** The candidates when the API asks which project a request belongs to (409 project_choice_required), else null. */
export function projectChoice(error: unknown): ProjectCandidate[] | null {
  if (!(error instanceof ApiError) || error.code !== 'project_choice_required') return null
  const details = error.details as { candidates?: ProjectCandidate[] } | null
  return Array.isArray(details?.candidates) ? details.candidates : []
}

function Composer() {
  const config = useConfig()
  const navigate = useNavigate()
  const tracker = useJobTracker()
  const create = useCreateRun()
  const [requirement, setRequirement] = useState(loadDraft)
  const [planner, setPlanner] = useState<string | null>(null)
  const [method, setMethod] = useState<'template' | 'generated'>('template')
  // A second click can arrive before React has re-rendered the disabled button, so guard synchronously too.
  const submitting = useRef(false)
  const chosen = planner ?? config.data?.default_planner ?? 'rule'
  const ollama = useOllamaStatus(chosen === 'ollama')
  const models = useModels(method === 'generated')
  const max = config.data?.limits.requirement_max_chars ?? 2000
  const length = requirement.trim().length
  const writesOff = config.data ? !config.data.writes_enabled : false
  const invalid = length === 0 || length > max

  useEffect(() => {
    try { sessionStorage.setItem(DRAFT_KEY, requirement) } catch { /* draft not saved */ }
  }, [requirement])

  function submit(event: FormEvent) {
    event.preventDefault()
    start({})
  }

  /** Start the plan. `target` answers the project question: a project to continue, or a new project. */
  function start(target: { project_id?: string; new_project?: boolean }) {
    if (invalid || writesOff || submitting.current) return
    submitting.current = true
    create.mutate(
      { requirement: requirement.trim(), planner: chosen as 'rule' | 'ollama', ...(method === 'generated' ? { build_method: 'generated' as const } : {}), ...target },
      {
        onSettled: () => { submitting.current = false },
        onSuccess: (accepted) => {
          tracker.track({ jobId: accepted.job_id, kind: 'plan', runId: accepted.run_id, label: truncate(requirement, 48) })
          navigate(accepted.run_id ? `/planning/${accepted.run_id}?job=${accepted.job_id}` : `/planning?job=${accepted.job_id}`)
        },
      },
    )
  }

  const choice = create.isError ? projectChoice(create.error) : null
  const failure = create.isError && !choice ? submitErrorText(create.error) : null

  return (
    <form className="stack" onSubmit={submit} aria-label="New plan">
      <div className="field">
        <label className="field-label" htmlFor="requirement">What should be built?</label>
        <textarea
          id="requirement" className="textarea" value={requirement} onChange={(event) => setRequirement(event.target.value)}
          placeholder="Describe the software in plain language, for example: a to-do website where users can log in and save their tasks."
          aria-describedby="requirement-hint"
        />
        <div className="composer-meta" id="requirement-hint">
          <span className="field-hint">Features such as login, storage, web pages or an API are detected from your words.</span>
          <span className={`counter${length > max ? ' is-over' : ''}`}>{length.toLocaleString()} / {max.toLocaleString()}</span>
        </div>
      </div>

      {config.data && config.data.examples.length > 0 ? (
        <div className="field">
          <span className="field-hint">Try an example</span>
          <div className="example-list">
            {config.data.examples.map((example) => (
              <button type="button" key={example.label} className="example" onClick={() => setRequirement(example.text)}>{example.label}</button>
            ))}
          </div>
        </div>
      ) : null}

      <div className="field">
        <span className="field-label" id="planner-label">Planner</span>
        <div className="segmented" role="group" aria-labelledby="planner-label">
          {(config.data?.planners ?? [{ key: 'rule', label: 'Rule-based (default)' }]).map((option) => (
            <button type="button" key={option.key} aria-pressed={chosen === option.key} onClick={() => setPlanner(option.key)}>
              {option.label}
            </button>
          ))}
        </div>
        {chosen === 'ollama' ? (
          ollama.isPending ? <span className="field-hint">Checking the local model…</span>
          : ollama.data?.ready ? <Banner tone="info">The local model is ready. An AI plan usually takes one to a few minutes. You can leave this page while it runs.</Banner>
          : <Banner tone="warn" title="The local model is not ready.">{ollama.data?.message ?? 'It could not be checked.'} AETHER will use the rule-based planner instead and say so.</Banner>
        ) : null}
      </div>

      <div className="field">
        <span className="field-label" id="method-label">How should the project be built?</span>
        <div className="segmented" role="group" aria-labelledby="method-label">
          <button type="button" aria-pressed={method === 'template'} onClick={() => setMethod('template')}>Tested template (default)</button>
          <button type="button" aria-pressed={method === 'generated'} onClick={() => setMethod('generated')}>Design and generate with local AI (experimental)</button>
        </div>
        {method === 'generated' ? (
          <>
            <span className="field-hint">An Architect designs the project first and you review it. After you approve, the local code model writes the files; every file is checked before anything is saved, and a tested template is the fallback when one fits.</span>
            {models.isPending ? <span className="field-hint">Checking the code model…</span>
            : models.data && !models.data.code_ready ? <Banner tone="warn" title="The code model is not ready.">{models.data.code_message} You can still create the plan: the design falls back to a simple rule-based one and generation will explain what is missing.</Banner>
            : models.data ? <Banner tone="info">The code model is ready. Designing and writing files with a small local model can take several minutes. You can leave this page while it runs.</Banner> : null}
          </>
        ) : null}
      </div>

      {writesOff ? <Banner tone="warn" title="The API is read-only.">It was started with --read-only, so new plans cannot be created.</Banner> : null}
      {failure ? <Banner tone="error" title={failure.title}>{failure.message}</Banner> : null}
      {choice ? (
        <Banner tone="warn" title="Which project is this about?">
          This refers to existing work, and more than one project could be meant. Nothing has been started.
          <div className="row" style={{ flexWrap: 'wrap', marginTop: 8 }}>
            {choice.map((candidate) => (
              <Button key={candidate.project_id} size="sm" onClick={() => start({ project_id: candidate.project_id })}>Continue “{candidate.name}”</Button>
            ))}
            <Button size="sm" variant="primary" onClick={() => start({ new_project: true })}>Start a new project</Button>
          </div>
        </Banner>
      ) : null}

      <div className="row">
        <Button type="submit" variant="primary" loading={create.isPending} disabled={invalid || writesOff} icon={<Sparkles size={15} />}>
          Generate plan
        </Button>
        {requirement ? <Button variant="ghost" onClick={() => setRequirement('')}>Clear</Button> : null}
      </div>
    </form>
  )
}

function Result({ runId, jobId }: { runId: string | undefined; jobId: string | null }) {
  const navigate = useNavigate()
  const tracker = useJobTracker()
  const job = useJob(jobId)
  const run = useRun(runId)
  const settle = useCallback(() => void run.refetch(), [run])

  // A planning job learns its run id when the run is first saved; move to that run's address when it does.
  const learnedRunId = job.data?.run_id
  useEffect(() => {
    if (jobId && learnedRunId && !runId) {
      tracker.attachRun(jobId, learnedRunId)
      navigate(`/planning/${learnedRunId}?job=${jobId}`, { replace: true })
    }
  }, [jobId, learnedRunId, runId, navigate, tracker])

  if (!runId && !jobId) {
    return (
      <Panel>
        <EmptyState title="Your plan will appear here" icon={<Sparkles size={26} />}>
          Describe what you want and generate a plan. You will review it, then approve or reject it before anything is built.
        </EmptyState>
      </Panel>
    )
  }

  return (
    <div className="stack">
      {jobId ? <Panel title="Planning job"><JobPanel jobId={jobId} onSettled={settle} slowAfterSeconds={45} /></Panel> : null}
      {runId ? (
        run.isPending ? <Panel><LoadingBlock rows={5} label="Loading plan" /></Panel>
        : run.isError ? <ErrorBanner error={run.error} onRetry={() => void run.refetch()} title="Could not load this plan." />
        : (
          <Panel title="Plan" flush actions={run.data.plan ? <a className="btn btn-sm" href={api.planDownloadUrl(runId)} download><Download size={13} /> plan.md</a> : undefined}>
            <div className="stack" style={{ padding: '18px 20px', margin: '0 -20px', borderBottom: '1px solid var(--line-strong)', gap: 10 }}>
              <div className="spread"><h2 style={{ fontSize: 16 }}>{truncate(run.data.requirement, 140)}</h2><StatusChip status={run.data.status} variant="tonal" /></div>
              <Features run={run.data} />
              {run.data.plan ? <span className="faint">{run.data.plan.steps.length} steps · {run.data.plan.planner_name}</span> : null}
            </div>
            {run.data.analysis ? (
              <div className="stack" style={{ padding: '18px 20px', margin: '0 -20px', borderBottom: '1px solid var(--line-strong)' }}>
                <h3>How AETHER understood this</h3>
                <UnderstandingPanel analysis={run.data.analysis} />
              </div>
            ) : null}
            {run.data.analysis?.snapshot ? (
              <div className="stack" style={{ padding: '18px 20px', margin: '0 -20px', borderBottom: '1px solid var(--line-strong)' }}>
                <h3>From the project's snapshot</h3>
                <SnapshotContextPanel runId={runId} />
              </div>
            ) : null}
            {run.data.status === 'running' && !run.data.plan ? <LoadingBlock rows={4} label="Planning in progress" /> : <PlanPanel run={run.data} />}
            {run.data.architecture ? (
              <div className="stack" style={{ padding: '18px 20px', margin: '0 -20px', borderTop: '1px solid var(--line-strong)' }}>
                <h3>Architecture</h3>
                <ArchitecturePanel architecture={run.data.architecture} />
              </div>
            ) : null}
            {run.data.status === 'awaiting_approval' ? (
              <div className="spread" style={{ padding: '16px 20px', margin: '0 -20px', borderTop: '1px solid var(--line-strong)' }}>
                <span className="muted">Nothing has been built. Review the plan, then approve or reject it.</span>
                <Link to={`/approvals/${runId}`} className="btn btn-primary">Review and decide <ArrowRight size={15} /></Link>
              </div>
            ) : null}
          </Panel>
        )
      ) : null}
    </div>
  )
}

export function PlanningPage() {
  const { runId } = useParams()
  const [search] = useSearchParams()
  return (
    <div className="stack" style={{ gap: 28 }}>
      <PageHead title="Planning" subtitle="The Manager reads your requirement, the Planner turns it into a phased plan, and the run stops at a checkpoint for your decision." />
      <div className="grid-split is-wide">
        <Panel title="Requirement"><Composer /></Panel>
        <Result runId={runId} jobId={search.get('job')} />
      </div>
    </div>
  )
}
