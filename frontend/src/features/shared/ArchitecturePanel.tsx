import { Banner } from '../../components/ui/States'
import type { Architecture } from '../../api/types'

type DataModel = NonNullable<Architecture['data_model']>
type Generation = NonNullable<Architecture['data_model_generation']>
type Coverage = NonNullable<Architecture['requirement_coverage']>
const COVERAGE_LABEL = { covered: 'Covered', partial: 'Partly covered', missing: 'Missing', unclear: 'Unclear' } as const
const STALE = { stale: 'This data model is stale.', invalid: 'This data model is not valid.' } as const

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

      {architecture.requirement_coverage ? <RequirementCoverage coverage={architecture.requirement_coverage} /> : null}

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

      {architecture.data_model_generation ? <DataModelGeneration generation={architecture.data_model_generation} /> : null}
      {architecture.data_model ? <DataModelTables model={architecture.data_model} /> : null}
      {architecture.data_model_note && architecture.data_model_generation?.status !== 'unavailable'
        ? <p className="faint">{architecture.data_model_note}</p> : null}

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

/** Whether the design covers what the user's request states. Only a design with nothing missing or partly covered is called complete. */
function RequirementCoverage({ coverage }: { coverage: Coverage }) {
  const total = coverage.items.length
  if (total === 0) return null
  const gaps = coverage.items.filter((item) => item.status === 'missing' || item.status === 'partial')
  const unclear = coverage.items.filter((item) => item.status === 'unclear')
  const counts = (['covered', 'partial', 'missing', 'unclear'] as const)
    .filter((status) => coverage[status] > 0).map((status) => `${coverage[status]} ${COVERAGE_LABEL[status].toLowerCase()}`).join(' · ')
  return (
    <div className="stack" style={{ gap: 6 }} aria-label="Requirement coverage">
      {coverage.complete ? (
        <p>Requirements: all {coverage.covered} stated in the request are covered by the {coverage.checked_against}.</p>
      ) : (
        <Banner tone="warn" title={`The design is valid but incomplete: ${gaps.length} of ${total} stated requirements ${gaps.length === 1 ? 'is' : 'are'} missing or only partly covered.`}>
          <ul style={{ display: 'grid', gap: 2 }}>
            {gaps.map((item) => (
              <li key={item.text}><strong>{COVERAGE_LABEL[item.status]}:</strong> {item.text}{item.detail ? ` (${item.detail})` : ''}</li>
            ))}
          </ul>
          {coverage.correction ? <p className="faint">The Architect was asked once to add what was missing.</p> : null}
        </Banner>
      )}
      {unclear.length > 0 ? (
        <p className="faint">Unclear: {unclear.map((item) => `${item.text}${item.detail ? ` (${item.detail})` : ''}`).join('; ')}</p>
      ) : null}
      <details>
        <summary className="faint">Requirements from the request: {counts}</summary>
        <div className="table-scroll">
          <table className="table" aria-label="All stated requirements">
            <thead><tr><th>Requirement</th><th>Status</th><th>Covered by</th></tr></thead>
            <tbody>{coverage.items.map((item) => (
              <tr key={item.text}>
                <td>{item.text}</td>
                <td><span className={item.status === 'covered' ? 'tag tag-accent' : item.status === 'unclear' ? 'tag' : 'tag tag-warn'}>{COVERAGE_LABEL[item.status]}</span></td>
                <td className="muted">{item.satisfied_by || '–'}{item.status === 'covered' && item.detail ? <span className="faint"> ({item.detail})</span> : null}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      </details>
    </div>
  )
}

/** How the Architect's separate data-model request went: first attempt, after one retry, unavailable, or not needed. */
function DataModelGeneration({ generation }: { generation: Generation }) {
  if (generation.status === 'unavailable') {
    const title = generation.problems.length > 0
      ? `No data model: the model's answer failed validation ${generation.problems.length === 1 ? 'once' : 'twice'}.`
      : 'No data model: it could not be requested.'
    return (
      <Banner tone="warn" title={title}>
        {generation.reason} The rest of the architecture is kept. No partial data model is used, so the Reviewer has none to compare the schema with.
      </Banner>
    )
  }
  const text = {
    generated: `Data model: generated by ${generation.source} and validated on the first attempt.`,
    generated_after_retry: `Data model: generated by ${generation.source} and validated after one retry.`,
    not_required: 'Data model: not required, because this project does not need a database.',
  }[generation.status]
  return (
    <div className="stack" style={{ gap: 2 }} aria-label="Data model generation">
      <p className={generation.status === 'not_required' ? 'faint' : undefined}>{text}</p>
      {generation.status === 'generated_after_retry' && generation.problems[0]
        ? <p className="faint">The first answer was rejected: {generation.problems[0]}</p> : null}
    </div>
  )
}

/** The Architect's database design: one table per entity, with keys, required fields, references and relationships. */
function DataModelTables({ model }: { model: DataModel }) {
  const problem = model.status === 'stale' || model.status === 'invalid' ? STALE[model.status] : null
  return (
    <div className="stack" style={{ gap: 6 }} aria-label="Data model">
      <div className="label">Data model</div>
      {problem ? <Banner tone="warn" title={problem}>{model.reason} The Reviewer does not compare the schema with it.</Banner> : null}
      {model.tables.map((table) => (
        <div key={table.name} className="table-scroll">
          <table className="table" aria-label={`Table ${table.name}`}>
            <thead><tr><th className="mono">{table.name}</th><th>Type</th><th>Constraints</th></tr></thead>
            <tbody>{table.fields.map((field) => (
              <tr key={field.name}>
                <td className="mono">{field.name}</td>
                <td className="mono muted">{field.type}</td>
                <td className="muted">{[field.primary_key ? 'primary key' : '', field.required ? 'required' : 'optional', field.unique ? 'unique' : '',
                  field.references ? `references ${field.references}` : ''].filter(Boolean).join(', ')}</td>
              </tr>
            ))}</tbody>
          </table>
          {table.unique.length + table.indexes.length > 0 ? (
            <p className="faint mono">{[...table.unique.map((u) => `unique (${u.join(', ')})`), ...table.indexes.map((i) => `index (${i.join(', ')})`)].join(' · ')}</p>
          ) : null}
        </div>
      ))}
      {model.relationships.length > 0 ? (
        <ul className="muted" style={{ display: 'grid', gap: 2 }}>
          {model.relationships.map((r) => (
            <li key={`${r.from_table}-${r.to_table}-${r.via ?? r.field ?? ''}`}>
              {r.from_table} {r.cardinality} {r.to_table} <span className="faint mono">{r.via ? `via ${r.via}` : `${r.to_table}.${r.field ?? ''}`}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  )
}
