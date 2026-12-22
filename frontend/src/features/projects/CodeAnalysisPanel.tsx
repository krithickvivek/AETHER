import type { CodeAnalysis } from '../../api/types'
import { Banner } from '../../components/ui/States'
import { BasisTag, EvidenceList } from '../shared/Evidence'

/** What the contents of the snapshot's source files showed: each finding says whether it was observed or inferred and names the file that supports it. */
export function CodeAnalysisPanel({ code }: { code: CodeAnalysis }) {
  return (
    <section className="stack" style={{ gap: 14 }} aria-label="What the code shows">
      <div>
        <div className="label">What the code shows <span className="faint">({code.files_inspected} of {code.source_files} source files read; static reading only, nothing was run)</span></div>
        {code.findings.length ? (
          <ul className="plain-list">
            {code.findings.map((f) => <li key={f.statement}>{f.statement} <BasisTag basis={f.basis} confidence={f.confidence} /><EvidenceList evidence={f.evidence} /></li>)}
          </ul>
        ) : <p className="muted">The source files showed nothing that could be stated with evidence.</p>}
      </div>
      {code.routes.length ? (
        <details>
          <summary>HTTP routes ({code.routes.length})</summary>
          <table className="table" aria-label="Routes">
            <thead><tr><th>Method</th><th>Path</th><th>Handler</th><th>Evidence</th></tr></thead>
            <tbody>{code.routes.map((r) => <tr key={`${r.method} ${r.path} ${r.evidence[0]?.path}:${r.evidence[0]?.line}`}><td>{r.method}</td><td className="mono">{r.path}</td><td className="mono">{r.handler}</td><td><EvidenceList evidence={r.evidence} /></td></tr>)}</tbody>
          </table>
        </details>
      ) : null}
      {code.components.length ? (
        <details>
          <summary>Components and how they relate ({code.components.length})</summary>
          <ul className="plain-list">
            {code.components.map((c) => (
              <li key={c.name}>
                <span className="mono">{c.name}/</span> <span className="faint">{c.files} files</span>{c.responsibility ? <> — {c.responsibility} <BasisTag basis={c.responsibility_basis} /></> : null}
                {c.depends_on.length ? <span className="faint"> · depends on {c.depends_on.join(', ')}</span> : null}
              </li>
            ))}
          </ul>
          {code.relationships.length ? (
            <ul className="plain-list">
              {code.relationships.map((r) => <li key={`${r.from}>${r.to}`}><span className="mono">{r.from}</span> imports from <span className="mono">{r.to}</span> <span className="faint">({r.imports}×)</span> <BasisTag basis={r.basis} /><EvidenceList evidence={r.evidence} /></li>)}
            </ul>
          ) : null}
        </details>
      ) : null}
      {code.modules.length ? (
        <details>
          <summary>Important modules ({code.modules.length})</summary>
          <ul className="plain-list">
            {code.modules.map((m) => (
              <li key={m.path}>
                <span className="mono">{m.path}</span> — {m.summary || m.role} <BasisTag basis={m.summary ? 'observed' : m.role_basis} />
                {m.imported_by.length ? <span className="faint"> · used by {m.imported_by.length} file{m.imported_by.length === 1 ? '' : 's'}</span> : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {code.env_vars.length ? (
        <details>
          <summary>Environment variables the code reads ({code.env_vars.length}; names only)</summary>
          <ul className="plain-list">{code.env_vars.map((e) => <li key={e.name}><span className="mono">{e.name}</span> <span className="faint">{e.has_default ? 'has a default' : 'no default seen'}</span><EvidenceList evidence={e.evidence} /></li>)}</ul>
        </details>
      ) : null}
      {code.patterns.length ? (
        <div>
          <div className="label">Architectural patterns</div>
          <ul className="plain-list">{code.patterns.map((p) => <li key={p.name}><strong>{p.name}</strong> <BasisTag basis={p.basis} confidence={p.confidence} /> <span className="muted">{p.reasoning}</span><EvidenceList evidence={p.evidence} /></li>)}</ul>
        </div>
      ) : null}
      {code.not_inspected.length || code.unreadable.length || code.bounded ? (
        <Banner tone="warn" title="Not everything could be inspected.">
          <ul className="plain-list">
            {code.not_inspected.map((n) => <li key={n.language}>{n.language}: {n.files} file{n.files === 1 ? '' : 's'} recognised, content not analysed (<span className="mono">{n.examples.join(', ')}</span>)</li>)}
            {code.unreadable.map((u) => <li key={u.path}><span className="mono">{u.path}</span>: {u.reason}</li>)}
            {code.bounded ? <li>A limit stopped the analysis early, so the picture is incomplete.</li> : null}
          </ul>
        </Banner>
      ) : null}
    </section>
  )
}
