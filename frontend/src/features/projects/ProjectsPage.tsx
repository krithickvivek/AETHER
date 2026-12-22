import { FolderOpen, ShieldCheck } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { useCreateRun, useImportProject, usePreviewImport, useProject, useProjects, useSnapshot, useSnapshots } from '../../api/hooks'
import type { ImportLimits, ImportPreview, SnapshotSummary } from '../../api/types'
import { Button } from '../../components/ui/Button'
import { PageHead, Panel } from '../../components/ui/Page'
import { Banner, EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { CodeAnalysisPanel } from './CodeAnalysisPanel'
import { ProjectRooms } from './ProjectRooms'

const kb = (bytes: number) => (bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`)

/** The picture of a project AETHER built from the files it actually read, with every uncertainty stated. Shared by the preview and the saved snapshot. */
export function SnapshotSummaryPanel({ summary }: { summary: SnapshotSummary }) {
  const { purpose, architecture } = summary
  return (
    <div className="stack" style={{ gap: 14 }} aria-label="Project summary">
      <div>
        <div className="label">What it appears to be</div>
        {purpose.text ? <p>{purpose.text} <span className="faint">(from {purpose.source}; {purpose.confidence} confidence)</span></p>
          : <p className="muted">The purpose is not stated in the files that were read.</p>}
        {purpose.text && purpose.basis ? <p className="faint">{purpose.basis === 'inferred' ? 'Inferred from the code, not stated by the project.' : 'Stated in the project\'s own files.'}</p> : null}
      </div>
      <dl className="kv">
        <dt>Type</dt><dd>{summary.project_types.length ? summary.project_types.map((t) => `${t.name} (${t.confidence}: ${t.evidence.join(', ')})`).join('; ') : 'Not recognised'}</dd>
        <dt>Languages</dt><dd>{summary.languages.length ? summary.languages.map((l) => `${l.name} ${Math.round(l.share * 100)}% (${l.files} files)`).join(', ') : 'None found'}</dd>
        <dt>Frameworks</dt><dd>{summary.frameworks.length ? summary.frameworks.map((f) => `${f.name} (${f.evidence})`).join('; ') : 'None found in the manifests'}</dd>
        <dt>Tests</dt><dd>{summary.tests.files ? `${summary.tests.files} file${summary.tests.files === 1 ? '' : 's'}${summary.tests.framework ? ` (${summary.tests.framework})` : ''} in ${summary.tests.locations.join(', ')}` : 'No test files found'}</dd>
      </dl>
      <div>
        <div className="label">Entry points</div>
        {summary.entry_points.length ? <ul className="plain-list">{summary.entry_points.map((e) => <li key={`${e.path}:${e.kind}`}><span className="mono">{e.path}</span> <span className="faint">{e.kind}: {e.evidence}</span></li>)}</ul> : <p className="muted">None identified.</p>}
      </div>
      <div>
        <div className="label">Configuration and dependency manifests</div>
        <ul className="plain-list">
          {summary.config_files.map((c) => <li key={`c:${c.path}`}><span className="mono">{c.path}</span> <span className="faint">{c.kind}</span></li>)}
          {summary.dependency_manifests.map((m) => (
            <li key={`m:${m.path}`}><span className="mono">{m.path}</span> <span className="faint">{m.ecosystem ?? 'manifest'}, {m.parsed ? `${m.count} dependencies` : 'could not be parsed'}</span></li>
          ))}
          {!summary.config_files.length && !summary.dependency_manifests.length ? <li className="muted">None found.</li> : null}
        </ul>
      </div>
      <div>
        <div className="label">Structure</div>
        <ul className="plain-list">{summary.structure.map((row) => <li key={row.path}><span className="mono">{row.path}/</span> <span className="faint">{row.files} files{row.main_language ? `, mostly ${row.main_language}` : ''}</span></li>)}</ul>
      </div>
      <div>
        <div className="label">Architecture <span className="faint">({architecture.confidence} confidence; {architecture.basis})</span></div>
        <ul className="plain-list">{architecture.summary.map((line) => <li key={line}>{line}</li>)}</ul>
      </div>
      {summary.code ? <CodeAnalysisPanel code={summary.code} /> : <p className="faint">This snapshot was accepted before the contents of source files were inspected, so only names and manifests were read.</p>}
      <Banner tone={summary.complete ? 'info' : 'warn'} title={summary.complete ? 'What this summary does not know.' : 'This summary is incomplete.'}>
        <ul className="plain-list">{summary.uncertainty.map((line) => <li key={line}>{line}</li>)}</ul>
        {summary.unsupported.count ? <p className="faint">Not analysed (unsupported types): {Object.entries(summary.unsupported.by_extension).map(([ext, n]) => `${ext} ×${n}`).join(', ')}</p> : null}
      </Banner>
    </div>
  )
}

function CountsTable({ preview }: { preview: Pick<ImportPreview, 'counts'> }) {
  const { counts } = preview
  return (
    <div className="stack" style={{ gap: 10 }}>
      <div className="row">
        <span><strong>{counts.included_files}</strong> files included ({kb(counts.included_bytes)})</span>
        <span><strong>{counts.excluded_files}</strong> files excluded</span>
        <span><strong>{counts.excluded_directories}</strong> folders skipped</span>
      </div>
      {counts.by_reason.length ? (
        <table className="table" aria-label="Exclusion reasons">
          <thead><tr><th>Why they are left out</th><th className="num">Count</th></tr></thead>
          <tbody>{counts.by_reason.map((row) => <tr key={row.reason + row.label}><td>{row.label}</td><td className="num">{row.count}</td></tr>)}</tbody>
        </table>
      ) : <p className="muted">Nothing was excluded.</p>}
      {Object.keys(counts.skipped_directories).length ? (
        <p className="faint">Skipped folders: {Object.entries(counts.skipped_directories).map(([name, n]) => `${name}${n > 1 ? ` ×${n}` : ''}`).join(', ')}</p>
      ) : null}
    </div>
  )
}

function ImportForm() {
  const navigate = useNavigate()
  const [path, setPath] = useState('')
  const [name, setName] = useState('')
  const [limits, setLimits] = useState<ImportLimits>({})
  const preview = usePreviewImport()
  const accept = useImportProject()
  const data = preview.data
  const numeric = (key: keyof ImportLimits) => (event: React.ChangeEvent<HTMLInputElement>) => {
    const value = event.target.value.trim()
    setLimits((current) => ({ ...current, [key]: value === '' ? null : Number(value) }))
  }
  const run = () => { accept.reset(); preview.mutate({ path: path.trim(), limits }) }
  const acceptNow = () => {
    if (!data?.preview_token) return
    accept.mutate(
      { path: path.trim(), preview_token: data.preview_token, name: name.trim() || null, project_id: data.existing_project_id, limits },
      { onSuccess: (result) => { preview.reset(); setPath(''); setName(''); navigate(`/projects/${result.project_id}`) } },
    )
  }
  return (
    <Panel title="Add an existing folder">
      <div className="stack" style={{ gap: 14 }}>
        <p className="muted">
          AETHER reads the folder you choose, and only reads it. Nothing in it is changed, run or installed. It copies the readable source files into a
          snapshot of its own, and everything it later does with the project uses that snapshot.
        </p>
        <form className="stack" style={{ gap: 12 }} onSubmit={(event) => { event.preventDefault(); if (path.trim()) run() }}>
          <label className="field">
            <span className="label">Full path of the project folder</span>
            <input className="input mono" value={path} onChange={(event) => setPath(event.target.value)} placeholder="The full path of the folder" spellCheck={false} autoComplete="off" />
          </label>
          <details>
            <summary>Limits (defaults: 2,000 files, 256 KB per file, 25 MB in total)</summary>
            <div className="row" style={{ marginTop: 10 }}>
              <label className="field"><span className="label">Max files</span><input className="input" type="number" min={1} max={10000} value={limits.max_files ?? ''} onChange={numeric('max_files')} /></label>
              <label className="field"><span className="label">Max KB per file</span><input className="input" type="number" min={1} max={2048} value={limits.max_file_kb ?? ''} onChange={numeric('max_file_kb')} /></label>
              <label className="field"><span className="label">Max MB in total</span><input className="input" type="number" min={1} max={200} value={limits.max_total_mb ?? ''} onChange={numeric('max_total_mb')} /></label>
            </div>
            <p className="faint">Limits are never applied by cutting a project short: a folder over the file or total limit is refused, not partly imported.</p>
          </details>
          <div className="row"><Button type="submit" variant="primary" icon={<FolderOpen size={15} />} loading={preview.isPending} disabled={!path.trim()}>Preview (read only)</Button></div>
        </form>
        {preview.isError ? <ErrorBanner error={preview.error} /> : null}
        {data ? (
          <div className="stack" style={{ gap: 16 }} aria-label="Import preview">
            <div className="row"><strong>{data.folder_label}</strong>{data.git_repository ? <span className="tag">git repository</span> : null}{data.existing_project_id ? <span className="tag tag-accent">already imported: this adds a new snapshot</span> : null}</div>
            {data.violations.map((v) => <Banner key={v.code} tone="error" title="This folder is over a limit, so nothing can be imported.">{v.message}</Banner>)}
            {data.warnings.map((w) => <Banner key={w} tone="warn">{w}</Banner>)}
            <CountsTable preview={data} />
            {data.excluded.length ? (
              <details>
                <summary>Excluded items ({data.excluded.length}{data.excluded_truncated ? ', first 500 shown' : ''})</summary>
                <ul className="plain-list">{data.excluded.map((e) => <li key={e.path + e.reason}><span className="mono">{e.path}{e.is_dir ? '/' : ''}</span> <span className="faint">{e.label}</span></li>)}</ul>
              </details>
            ) : null}
            {data.summary ? <SnapshotSummaryPanel summary={data.summary} /> : null}
            {data.can_accept ? (
              <div className="stack" style={{ gap: 10 }}>
                <label className="field"><span className="label">Project name (optional)</span><input className="input" value={name} maxLength={60} onChange={(event) => setName(event.target.value)} placeholder="Named after the folder if left empty" /></label>
                <div className="row">
                  <Button variant="primary" icon={<ShieldCheck size={15} />} loading={accept.isPending} onClick={acceptNow}>Accept this snapshot</Button>
                  <Button variant="ghost" disabled={accept.isPending} onClick={() => { preview.reset(); accept.reset() }}>Cancel</Button>
                </div>
                <p className="faint">Accepting copies the {data.counts.included_files} included files and records their SHA-256 hashes. If the folder changes before you accept, you will be asked to preview again.</p>
              </div>
            ) : <div className="row"><Button variant="ghost" onClick={() => preview.reset()}>Close preview</Button></div>}
            {accept.isError ? (
              <ErrorBanner error={accept.error} onRetry={accept.error instanceof ApiError && ['import_changed', 'preview_required'].includes(accept.error.code) ? run : undefined} />
            ) : null}
          </div>
        ) : null}
      </div>
    </Panel>
  )
}

function SnapshotView({ projectId, snapshotId }: { projectId: string; snapshotId: string }) {
  const detail = useSnapshot(projectId, snapshotId)
  if (detail.isPending) return <LoadingBlock rows={4} label="Loading the snapshot" />
  if (detail.isError) return <ErrorBanner error={detail.error} onRetry={() => void detail.refetch()} />
  const data = detail.data
  return (
    <div className="stack" style={{ gap: 18 }}>
      <div className="row">
        <span className="mono">{data.snapshot.snapshot_id}</span>
        <span className="faint">{data.snapshot.created_at}</span>
        <span className={`tag ${data.integrity.ok ? 'tag-accent' : ''}`}>{data.integrity.ok ? `integrity verified (${data.integrity.checked} files)` : 'integrity problem'}</span>
        <span className="faint mono" title="SHA-256 of the file list">manifest {data.snapshot.manifest_hash.slice(0, 12)}</span>
      </div>
      {!data.integrity.ok ? <Banner tone="error" title="The stored snapshot no longer matches its manifest.">{data.integrity.problems.map((p) => `${p.path}: ${p.problem}`).join('; ')}</Banner> : null}
      <CountsTable preview={data} />
      <SnapshotSummaryPanel summary={data.summary} />
      <details>
        <summary>Included-file manifest ({data.files.length} files)</summary>
        <div className="table-scroll">
          <table className="table" aria-label="Included files">
            <thead><tr><th>Path</th><th className="num">Size</th><th className="num">Lines</th><th>SHA-256</th></tr></thead>
            <tbody>{data.files.map((f) => <tr key={f.path}><td className="mono">{f.path}</td><td className="num">{kb(f.size)}</td><td className="num">{f.lines}</td><td className="mono faint">{f.sha256.slice(0, 16)}</td></tr>)}</tbody>
          </table>
        </div>
      </details>
    </div>
  )
}

const EXAMPLES = ['Explain this project', 'Review this codebase', 'Identify potential issues in this codebase']

/** A request about an imported project: planned like any other, tied to the project's current snapshot, answered from it where AETHER can. */
function AskAboutProject({ projectId }: { projectId: string }) {
  const create = useCreateRun()
  const navigate = useNavigate()
  const [text, setText] = useState('')
  const ask = (requirement: string) => {
    create.mutate({ requirement, project_id: projectId }, {
      onSuccess: (accepted) => navigate(accepted.run_id ? `/planning/${accepted.run_id}?job=${accepted.job_id}` : `/planning?job=${accepted.job_id}`),
    })
  }
  return (
    <Panel title="Ask about this project">
      <form className="stack" style={{ gap: 10 }} onSubmit={(event) => { event.preventDefault(); if (text.trim()) ask(text.trim()) }}>
        <label className="field">
          <span className="label">What would you like to know?</span>
          <input className="input" value={text} maxLength={2000} onChange={(event) => setText(event.target.value)} placeholder="For example: explain how the tracking component works" />
        </label>
        <div className="row" style={{ flexWrap: 'wrap' }}>
          <Button variant="primary" type="submit" loading={create.isPending} disabled={!text.trim()}>Ask</Button>
          {EXAMPLES.map((example) => <button key={example} type="button" className="chip" disabled={create.isPending} onClick={() => setText(example)}>{example}</button>)}
        </div>
        <p className="faint">AETHER explains the project from its accepted snapshot (static inspection, no AI model, nothing is run, your original folder is not read). It can also review it read-only: potential issues are listed with file and line evidence and are never called confirmed bugs. Fixing, running or changing code is recorded and explained, but not carried out yet.</p>
        {create.isError ? <ErrorBanner error={create.error} /> : null}
      </form>
    </Panel>
  )
}

function ProjectDetail({ projectId }: { projectId: string }) {
  const project = useProject(projectId)
  const snapshots = useSnapshots(projectId)
  const [chosen, setChosen] = useState<string | null>(null)
  if (project.isPending) return <LoadingBlock rows={4} />
  if (project.isError) return <ErrorBanner error={project.error} onRetry={() => void project.refetch()} />
  const data = project.data
  const shown = chosen ?? data.current_snapshot_id ?? null
  return (
    <div className="stack">
      <Panel title={data.name} actions={<Link className="btn btn-ghost btn-sm" to="/projects">All projects</Link>}>
        <div className="stack" style={{ gap: 8 }}>
          <p>{data.description || <span className="muted">No description.</span>}</p>
          <div className="row"><span className="tag">{data.origin === 'imported' ? 'imported folder' : 'built by AETHER'}</span><span className="faint">{data.task_count} task{data.task_count === 1 ? '' : 's'}</span></div>
          {data.origin === 'imported' ? (
            <Banner tone="info" title="Reading and reviewing are available now; changing the code is not.">
              AETHER can explain and review this project from its snapshot, read-only. It can also make a few exact fixes (a bare except, a mutable default argument, yaml.load without a Loader) on an isolated copy: you see the diff and the test results and nothing reaches the project workspace until you approve it. Other changes (new features, debugging by running the code) need an agent that does not exist yet, so those requests are explained rather than started.
            </Banner>
          ) : null}
        </div>
      </Panel>
      <ProjectRooms projectId={projectId} live={data.tasks.some((t) => ['running', 'planning'].includes(t.status)) || data.active_run_id != null} />
      {data.origin === 'imported' && data.current_snapshot_id ? <AskAboutProject projectId={projectId} /> : null}
      {data.origin === 'imported' ? (
        <Panel title="Snapshots">
          {snapshots.isPending ? <LoadingBlock rows={2} /> : snapshots.isError ? <ErrorBanner error={snapshots.error} /> : (
            <div className="stack" style={{ gap: 14 }}>
              <div className="row" role="tablist" aria-label="Snapshots">
                {snapshots.data.snapshots.map((s) => (
                  <button key={s.snapshot_id} type="button" role="tab" aria-selected={shown === s.snapshot_id} className={`chip${shown === s.snapshot_id ? ' chip-on' : ''}`} onClick={() => setChosen(s.snapshot_id)}>
                    {s.snapshot_id}{s.current ? ' (current)' : ''} · {s.file_count} files
                  </button>
                ))}
              </div>
              {shown ? <SnapshotView projectId={projectId} snapshotId={shown} /> : <EmptyState title="No snapshot">This project has no accepted snapshot.</EmptyState>}
            </div>
          )}
        </Panel>
      ) : null}
    </div>
  )
}

export function ProjectsPage() {
  const { projectId } = useParams()
  const projects = useProjects()
  return (
    <div className="stack">
      <PageHead title="Projects" subtitle="Projects AETHER has built, and existing folders you add for it to read." />
      {projectId ? <ProjectDetail projectId={projectId} /> : (
        <>
          <ImportForm />
          <Panel title="All projects" flush>
            {projects.isPending ? <LoadingBlock rows={3} /> : projects.isError ? <div style={{ padding: '16px 0' }}><ErrorBanner error={projects.error} onRetry={() => void projects.refetch()} /></div> : projects.data.projects.length === 0 ? (
              <EmptyState title="No projects yet">Describe something to build on the Planning page, or add an existing folder above.</EmptyState>
            ) : (
              <ul className="plain-list" style={{ margin: 0 }}>
                {projects.data.projects.map((p) => (
                  <li key={p.project_id} className="list-row">
                    <Link to={`/projects/${p.project_id}`}><strong>{p.name}</strong></Link>{' '}
                    <span className="tag">{p.origin === 'imported' ? 'imported' : 'built'}</span>{' '}
                    <span className="faint">{p.task_count} task{p.task_count === 1 ? '' : 's'}{p.snapshot_count ? ` · ${p.snapshot_count} snapshot${p.snapshot_count === 1 ? '' : 's'}` : ''}</span>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </>
      )}
    </div>
  )
}
