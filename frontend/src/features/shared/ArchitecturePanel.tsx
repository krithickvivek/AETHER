import { Banner } from '../../components/ui/States'
import type { Architecture } from '../../api/types'

/** The Architect's validated design, exactly as the API reports it. Shown before anything is generated. */
export function ArchitecturePanel({ architecture }: { architecture: Architecture }) {
  const byModel = architecture.source !== 'rule-based'
  return (
    <div className="stack" style={{ gap: 14 }}>
      <div className="stack" style={{ gap: 4 }}>
        <div className="row">
          <span className="tag tag-accent">{architecture.app_type.replace(/_/g, ' ')}</span>
          <span className="tag">{architecture.language}</span>
          <span className="faint">designed by {byModel ? architecture.source : 'the rule-based architect'}</span>
        </div>
        <p>{architecture.summary}</p>
      </div>

      {architecture.fallback_reason ? (
        <Banner tone="warn" title="The local model's design was not used.">
          {architecture.fallback_reason} A simple rule-based design is shown instead.
        </Banner>
      ) : null}

      <dl className="kv">
        <dt>Stack</dt><dd>{architecture.stack.join(', ') || '–'}</dd>
        <dt>Modules</dt><dd>{architecture.modules.join(', ') || '–'}</dd>
        {architecture.dependencies.length > 0 ? (
          <><dt>Dependencies</dt><dd className="mono">{architecture.dependencies.join(', ')} <span className="faint">(named only; AETHER never installs them)</span></dd></>
        ) : null}
        {architecture.entities.length > 0 ? (
          <><dt>Data</dt><dd>{architecture.entities.map((entity) => `${entity.name} (${entity.fields.join(', ')})`).join('; ')}</dd></>
        ) : null}
      </dl>

      {architecture.endpoints.length > 0 ? (
        <div className="table-scroll">
          <table className="table">
            <thead><tr><th>Method</th><th>Path</th><th>Purpose</th></tr></thead>
            <tbody>{architecture.endpoints.map((endpoint) => (
              <tr key={`${endpoint.method} ${endpoint.path}`}><td className="mono">{endpoint.method}</td><td className="mono">{endpoint.path}</td><td className="muted">{endpoint.summary}</td></tr>
            ))}</tbody>
          </table>
        </div>
      ) : null}

      <div className="table-scroll">
        <table className="table" aria-label="Files in the architecture">
          <thead><tr><th>File the Developer would write</th><th>Purpose</th></tr></thead>
          <tbody>{architecture.files.map((file) => (
            <tr key={file.path}><td className="mono">{file.path}</td><td className="muted">{file.purpose}</td></tr>
          ))}</tbody>
        </table>
      </div>

      {architecture.decisions.length > 0 ? (
        <ul className="muted" style={{ display: 'grid', gap: 3 }}>
          {architecture.decisions.map((decision) => (
            <li key={decision.topic}><strong style={{ color: 'var(--text)' }}>{decision.topic}:</strong> {decision.choice}. {decision.reason}</li>
          ))}
        </ul>
      ) : null}
    </div>
  )
}
