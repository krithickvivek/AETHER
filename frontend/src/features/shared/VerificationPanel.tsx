import type { Review, TestReport } from '../../api/types'
import { Banner } from '../../components/ui/States'
import { StatusChip } from '../../components/ui/Status'
import { formatDuration, plural } from '../../lib/format'

const SEVERITY = { blocker: { status: 'failed', label: 'Blocker' }, major: { status: 'waiting', label: 'Major' }, minor: { status: 'info', label: 'Minor' } } as const
const SHOWN = 60

/** The Reviewer's findings: a static read of the generated files. It never runs or changes them. */
export function ReviewPanel({ review }: { review: Review }) {
  const ok = review.verdict === 'ok'
  const shown = review.findings.slice(0, SHOWN)
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div className="row" style={{ flexWrap: 'wrap', gap: 12 }}>
        <StatusChip status={ok ? 'done' : 'waiting'} label={ok ? 'No blocking problems' : 'Changes requested'} variant="tonal" />
        <span className="muted">{plural(review.files_reviewed, 'file')} reviewed</span>
        <span className="faint">{review.blockers} blocker · {review.majors} major · {review.minors} minor</span>
      </div>
      {review.database ? <DatabaseSummary database={review.database} /> : null}
      {review.findings.length === 0 ? <p className="muted">The review found nothing to report.</p> : (
        <div className="table-scroll">
          <table className="table" aria-label="Review findings">
            <thead><tr><th>Severity</th><th>Where</th><th>Finding</th></tr></thead>
            <tbody>
              {shown.map((finding, index) => (
                <tr key={`${finding.rule}-${finding.path}-${finding.line}-${index}`}>
                  <td><StatusChip status={SEVERITY[finding.severity].status} label={SEVERITY[finding.severity].label} /></td>
                  <td className="mono muted">{finding.path ? `${finding.path}${finding.line ? `:${finding.line}` : ''}` : 'Whole project'}</td>
                  <td>{finding.message}<div className="faint">{finding.recommendation}</div></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {review.findings.length > SHOWN ? <p className="faint">Showing the first {SHOWN} of {review.findings.length} findings.</p> : null}
      {review.not_checked.length > 0 ? (
        <div className="stack" style={{ gap: 4 }}>
          <div className="label">Not checked</div>
          <ul className="muted" style={{ display: 'grid', gap: 2 }}>{review.not_checked.map((line) => <li key={line}>· {line}</li>)}</ul>
        </div>
      ) : null}
    </div>
  )
}

/** The Reviewer's database specialist: what it read. Its findings are in the table with the others, each starting with its certainty. */
function DatabaseSummary({ database }: { database: NonNullable<Review['database']> }) {
  if (database.state === 'none') return <p className="faint">Database: no database files were found, so none were checked.</p>
  const tables = database.tables
  return (
    <div className="stack" style={{ gap: 4 }} aria-label="Database review">
      <div className="label">Database</div>
      <span className="muted">
        {plural(tables.length, 'table')} · {database.dialect === 'unknown' ? 'database not identified' : database.dialect}
        {database.migrations.length > 0 ? ` · ${plural(database.migrations.length, 'migration')}` : ''}
        {' · '}{database.confirmed} confirmed · {plural(database.warnings, 'warning')} · {plural(database.suggestions, 'suggestion')}
      </span>
      {database.data_model && database.data_model.status !== 'not_required' ? (
        <span className="muted">
          Architect's data model: {database.data_model.status === 'current'
            ? `compared (${plural(database.data_model.tables, 'table')}) · ${database.data_model.confirmed} confirmed · ${plural(database.data_model.warnings, 'warning')} · ${plural(database.data_model.suggestions, 'suggestion')}`
            : database.data_model.reason}
        </span>
      ) : null}
      {tables.length > 0 ? (
        <span className="faint mono">{tables.slice(0, 12).map((t) => `${t.name} (${t.columns_known ? t.columns.length : '?'})`).join(', ')}{tables.length > 12 ? ', …' : ''}</span>
      ) : null}
    </div>
  )
}

const RUN_STATUS: Record<TestReport['status'], { status: string; label: string }> = {
  passed: { status: 'done', label: 'Passed' }, failed: { status: 'failed', label: 'Failed' }, error: { status: 'failed', label: 'Error' },
  timeout: { status: 'failed', label: 'Timed out' }, killed: { status: 'failed', label: 'Stopped' },
  unavailable: { status: 'waiting', label: 'Not run' }, blocked: { status: 'waiting', label: 'Not run' }, no_tests: { status: 'pending', label: 'No tests' },
}
const OUTCOME = { passed: { status: 'done', label: 'Passed' }, failed: { status: 'failed', label: 'Failed' }, error: { status: 'failed', label: 'Error' },
  skipped: { status: 'pending', label: 'Skipped' }, unexecuted: { status: 'pending', label: 'Not run' } } as const

/** The Tester's report. "Passed" appears only for tests that really ran inside the isolated sandbox. */
export function TestPanel({ report }: { report: TestReport }) {
  const state = RUN_STATUS[report.status]
  const notRun = !report.executed
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div className="row" style={{ flexWrap: 'wrap', gap: 12 }}>
        <StatusChip status={state.status} label={state.label} variant="tonal" />
        <span className="muted">{report.executed ? 'Run in an isolated sandbox with no network' : 'Nothing was executed'}</span>
      </div>
      {notRun || report.status !== 'passed' ? (
        <Banner tone={notRun ? 'warn' : 'error'} title={notRun ? 'The tests were not run.' : 'Not every test passed.'}>{report.reason}</Banner>
      ) : <p className="muted">{report.reason}</p>}
      <dl className="kv">
        <dt>Passed</dt><dd>{report.passed}</dd>
        <dt>Failed</dt><dd>{report.failed + report.errors}</dd>
        <dt>Skipped</dt><dd>{report.skipped}</dd>
        <dt>Not run</dt><dd>{report.unexecuted}</dd>
        {report.duration_s !== null ? <><dt>Duration</dt><dd>{formatDuration(report.duration_s * 1000)}</dd></> : null}
        {report.sandbox ? <><dt>Sandbox</dt><dd className="mono">{report.sandbox}</dd></> : null}
        {report.command.length > 0 ? <><dt>Command</dt><dd className="mono">{report.command.join(' ')}</dd></> : null}
      </dl>
      {report.tests.length > 0 ? (
        <div className="table-scroll" style={{ maxHeight: 360, overflowY: 'auto' }}>
          <table className="table" aria-label="Test results">
            <thead><tr><th>Test</th><th>Result</th></tr></thead>
            <tbody>
              {report.tests.map((test) => (
                <tr key={test.id}>
                  <td className="mono">{test.id}{test.message && test.outcome !== 'skipped' ? <details><summary className="faint">Details</summary><pre className="faint" style={{ whiteSpace: 'pre-wrap' }}>{test.message}</pre></details> : null}</td>
                  <td><StatusChip status={OUTCOME[test.outcome].status} label={OUTCOME[test.outcome].label} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {report.stderr_tail || report.stdout_tail ? (
        <details><summary className="muted">Raw output (the end of it)</summary>
          <pre className="faint" style={{ whiteSpace: 'pre-wrap', maxHeight: 280, overflow: 'auto' }}>{[report.stdout_tail, report.stderr_tail].filter(Boolean).join('\n')}</pre>
        </details>
      ) : null}
      {report.not_verified.length > 0 ? (
        <ul className="faint" style={{ display: 'grid', gap: 2 }}>{report.not_verified.map((line) => <li key={line}>· {line}</li>)}</ul>
      ) : null}
    </div>
  )
}
