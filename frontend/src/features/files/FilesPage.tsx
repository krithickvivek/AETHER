import { ChevronDown, ChevronRight, File as FileIcon, Folder, Search } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useFileContent, useFiles } from '../../api/hooks'
import type { FileInfo } from '../../api/types'
import { useRunGroups } from '../../app/derived'
import { CodeViewer } from '../../components/ui/CodeViewer'
import { PageHead, Panel } from '../../components/ui/Page'
import { Banner, EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { buildTree, formatBytes, plural, type TreeNode } from '../../lib/format'
import { RunPicker } from '../shared/RunPicker'

function TreeView({ nodes, selected, onSelect, sizes, depth = 0 }: { nodes: TreeNode[]; selected: string | null; onSelect: (path: string) => void; sizes: Map<string, number>; depth?: number }) {
  const [closed, setClosed] = useState<Set<string>>(new Set())
  return (
    <>
      {nodes.map((node) => {
        const isClosed = closed.has(node.path)
        if (!node.isFile) {
          return (
            <div key={node.path}>
              <button type="button" className="tree-row" style={{ paddingLeft: 8 + depth * 14 }} aria-expanded={!isClosed}
                onClick={() => setClosed((current) => { const next = new Set(current); if (next.has(node.path)) next.delete(node.path); else next.add(node.path); return next })}>
                {isClosed ? <ChevronRight size={14} /> : <ChevronDown size={14} />}<Folder size={14} /><span className="tree-name">{node.name}</span>
              </button>
              {isClosed ? null : <TreeView nodes={node.children} selected={selected} onSelect={onSelect} sizes={sizes} depth={depth + 1} />}
            </div>
          )
        }
        return (
          <button type="button" key={node.path} className={`tree-row${selected === node.path ? ' is-selected' : ''}`} style={{ paddingLeft: 8 + depth * 14 + 18 }} onClick={() => onSelect(node.path)} aria-current={selected === node.path ? 'true' : undefined}>
            <FileIcon size={14} /><span className="tree-name">{node.name}</span><span className="tree-size">{formatBytes(sizes.get(node.path) ?? 0)}</span>
          </button>
        )
      })}
    </>
  )
}

function Viewer({ runId, path, info }: { runId: string; path: string; info: FileInfo | undefined }) {
  const file = useFileContent(runId, path)
  if (file.isPending) return <Panel><LoadingBlock rows={8} label="Loading file" /></Panel>
  if (file.isError) return <ErrorBanner error={file.error} onRetry={() => void file.refetch()} title="This file could not be shown." />
  const data = file.data
  return (
    <div className="stack">
      {data.missing ? <Banner tone="error" title="The file is no longer on disk.">It was recorded when the Developer wrote it but has since been removed.</Banner> : null}
      {data.changed && !data.missing ? <Banner tone="warn" title="This file changed after it was generated.">Its checksum differs from the one recorded by the Developer, so it was edited outside AETHER.</Banner> : null}
      {data.content === null ? (
        <Panel><EmptyState title="No text to show">{data.missing ? 'The file is missing.' : 'This file cannot be shown as text.'}</EmptyState></Panel>
      ) : (
        <CodeViewer path={data.path} language={data.language} content={data.content}
          meta={<><span className="faint">{formatBytes(data.size)}</span>{data.changed ? <span className="tag tag-warn">changed</span> : <span className="tag">unchanged</span>}</>} />
      )}
      <div className="faint" style={{ display: 'flex', gap: 16, flexWrap: 'wrap' }}>
        <span>sha256 <span className="mono">{data.sha256.slice(0, 16)}…</span></span>
        {info && info.covers.length ? <span>carries out plan steps {info.covers.join(', ')}</span> : null}
        <span>Generated code has not been run.</span>
      </div>
    </div>
  )
}

export function FilesPage() {
  const { runId } = useParams()
  const [search, setSearch] = useSearchParams()
  const navigate = useNavigate()
  const { query, withFiles } = useRunGroups()
  const files = useFiles(runId)
  const path = search.get('path')
  const [filter, setFilter] = useState('')
  const list = useMemo(() => files.data?.files ?? [], [files.data])
  const shown = useMemo(() => { const needle = filter.trim().toLowerCase(); return needle ? list.filter((file) => file.path.toLowerCase().includes(needle)) : list }, [list, filter])
  const tree = useMemo(() => buildTree(shown.map((file) => file.path)), [shown])
  const sizes = useMemo(() => new Map(list.map((file) => [file.path, file.size])), [list])

  useEffect(() => {
    const first = withFiles[0]?.run_id
    if (!runId && first) navigate(`/files/${first}`, { replace: true })
  }, [runId, withFiles, navigate])

  useEffect(() => {
    if (runId && !path && list.length > 0) {
      const preferred = list.find((file) => /readme/i.test(file.path)) ?? list[0]
      if (preferred) setSearch({ path: preferred.path }, { replace: true })
    }
  }, [runId, path, list, setSearch])

  return (
    <div className="stack" style={{ gap: 28 }}>
      <PageHead title="Files" subtitle="The project files the Developer wrote, read through the API. Only files recorded for the run can be opened."
        actions={withFiles.length > 0 ? <RunPicker entries={withFiles} value={runId ?? null} onChange={(id) => navigate(`/files/${id}`)} label="Project" /> : undefined} />
      {query.isError ? <ErrorBanner error={query.error} onRetry={() => void query.refetch()} /> : null}
      {!runId ? (
        query.isPending ? <Panel><LoadingBlock rows={4} /></Panel> :
        <Panel><EmptyState title="No generated projects yet" action={<Link className="btn btn-sm" to="/approvals">Review approvals</Link>}>Files appear here after you approve a plan and the Developer has finished.</EmptyState></Panel>
      ) : files.isPending ? <Panel><LoadingBlock rows={6} /></Panel>
      : files.isError ? <ErrorBanner error={files.error} onRetry={() => void files.refetch()} title="Could not list the files." />
      : list.length === 0 ? <Panel><EmptyState title="This run has no files">{files.data.workspace?.exists ? 'The workspace is empty.' : 'Nothing was generated for this run (it may be waiting, rejected or have failed).'}</EmptyState></Panel>
      : (
        <div className="file-layout">
          <Panel title={plural(list.length, 'file')} flush>
            {files.data.workspace ? <div className="faint mono" style={{ padding: '10px 0 0', overflowWrap: 'anywhere', fontSize: 12 }} title={files.data.workspace.display_path}>{files.data.workspace.display_path}</div> : null}
            <div className="tree-search">
              <Search size={14} aria-hidden="true" />
              <input type="search" className="input" placeholder="Filter files" aria-label="Filter files" value={filter} onChange={(event) => setFilter(event.target.value)} />
            </div>
            {shown.length === 0 ? <p className="faint" style={{ padding: '8px 0 14px' }}>No file matches “{filter}”.</p> : null}
            <div className="tree" role="tree" aria-label="Project files"><TreeView nodes={tree} selected={path} sizes={sizes} onSelect={(next) => setSearch({ path: next })} /></div>
          </Panel>
          {path ? <Viewer key={`${runId}:${path}`} runId={runId} path={path} info={list.find((file) => file.path === path)} /> : <Panel><EmptyState title="Select a file" /></Panel>}
        </div>
      )}
    </div>
  )
}
