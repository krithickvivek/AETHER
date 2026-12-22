import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { Review, TestReport } from '../../api/types'
import { ReviewPanel, TestPanel } from './VerificationPanel'

const review = (over: Partial<Review> = {}): Review => ({
  verdict: 'changes_requested', files_reviewed: 4, blockers: 1, majors: 1, minors: 1, source: 'deterministic static analysis',
  not_checked: ['The project was not run: nothing here shows that it works.'],
  findings: [
    { path: 'app.py', line: 3, severity: 'blocker', rule: 'syntax-error', message: 'Python syntax error: invalid syntax.', recommendation: 'Fix the syntax.', certainty: '' },
    { path: 'db.py', line: 9, severity: 'major', rule: 'sql-injection-risk', message: 'A database query is built by joining text.', recommendation: 'Use placeholders.', certainty: '' },
    { path: '', line: null, severity: 'minor', rule: 'no-readme', message: 'The project has no README.', recommendation: 'Add one.', certainty: '' },
  ], database: null, ...over,
})
const report = (over: Partial<TestReport> = {}): TestReport => ({
  status: 'unavailable', reason: 'The tests were found but not run: No sandbox is configured (AETHER_SANDBOX is off).', executed: false, framework: 'unittest',
  command: ['python', '-m', 'unittest', 'discover', '-s', 'tests', '-v'], passed: 0, failed: 0, skipped: 0, errors: 0, unexecuted: 2, exit_code: null, duration_s: null,
  tests: [{ id: 'test_app.AddTests.test_add', outcome: 'unexecuted', message: '' }, { id: 'test_app.AddTests.test_sub', outcome: 'unexecuted', message: '' }],
  stdout_tail: '', stderr_tail: '', sandbox: null, not_verified: ['Only the project\'s own tests were run.'], ...over,
})

describe('ReviewPanel', () => {
  it('shows the verdict, the counts and every finding with where it is and what to do', () => {
    render(<ReviewPanel review={review()} />)
    expect(screen.getByText('Changes requested')).toBeInTheDocument()
    expect(screen.getByText('4 files reviewed')).toBeInTheDocument()
    expect(screen.getByText('1 blocker · 1 major · 1 minor')).toBeInTheDocument()
    const table = screen.getByRole('table', { name: 'Review findings' })
    expect(within(table).getByText('app.py:3')).toBeInTheDocument()
    expect(within(table).getByText('Whole project')).toBeInTheDocument()
    expect(within(table).getByText('Use placeholders.')).toBeInTheDocument()
    expect(within(table).getByText('Blocker')).toBeInTheDocument()
    expect(screen.getByText(/nothing here shows that it works/)).toBeInTheDocument()
  })

  it('says so when there is nothing to report and caps a very long list', () => {
    const { rerender } = render(<ReviewPanel review={review({ verdict: 'ok', blockers: 0, majors: 0, minors: 0, findings: [] })} />)
    expect(screen.getByText('No blocking problems')).toBeInTheDocument()
    expect(screen.getByText('The review found nothing to report.')).toBeInTheDocument()
    const many = Array.from({ length: 75 }, (_, n) => ({ path: `f${n}.py`, line: n + 1, severity: 'minor' as const, rule: 'r', message: `m${n}`, recommendation: 'x', certainty: '' as const }))
    rerender(<ReviewPanel review={review({ findings: many })} />)
    expect(screen.getByText('Showing the first 60 of 75 findings.')).toBeInTheDocument()
  })

  it('shows what the database specialist read, or that there were no database files', () => {
    const database = {
      state: 'analysed' as const, message: '', dialect: 'sqlite', schema_files: ['db/schema.sql'], migrations: [], down_migrations: [], indexes: [], models: [],
      tables: [
        { name: 'users', path: 'db/schema.sql', line: 1, origin: 'schema' as const, columns_known: true, primary_key: ['id'], foreign_keys: [],
          columns: [{ name: 'id', type: 'INTEGER', primary: true, not_null: false, unique: false, references: null }] },
      ],
      confirmed: 1, warnings: 2, suggestions: 0, not_checked: [],
    }
    const finding = { path: 'db/schema.sql', line: 2, severity: 'major' as const, rule: 'db-fk-unknown-table', certainty: 'confirmed' as const,
      message: 'Confirmed: Foreign key posts(author) references table authors, which no SQL file, migration or model in the project creates.', recommendation: 'Create that table.' }
    const { rerender } = render(<ReviewPanel review={review({ database, findings: [finding] })} />)
    const section = screen.getByLabelText('Database review')
    expect(within(section).getByText(/1 table · sqlite · 1 confirmed · 2 warnings · 0 suggestions/)).toBeInTheDocument()
    expect(within(section).getByText('users (1)')).toBeInTheDocument()
    expect(screen.getByText(/^Confirmed: Foreign key posts\(author\)/)).toBeInTheDocument()
    expect(within(section).queryByText(/Architect's data model/)).toBeNull()
    rerender(<ReviewPanel review={review({ database: { ...database, data_model: { status: 'current', reason: '', tables: 5, confirmed: 2, warnings: 1, suggestions: 0 } } })} />)
    expect(within(screen.getByLabelText('Database review')).getByText("Architect's data model: compared (5 tables) · 2 confirmed · 1 warning · 0 suggestions")).toBeInTheDocument()
    rerender(<ReviewPanel review={review({ database: { ...database, data_model: { status: 'stale', reason: 'The data model is stale: it was made for another run. It was not used.', tables: 0, confirmed: 0, warnings: 0, suggestions: 0 } } })} />)
    expect(screen.getByText(/Architect's data model: The data model is stale/)).toBeInTheDocument()
    rerender(<ReviewPanel review={review({ database: { ...database, state: 'none', tables: [] } })} />)
    expect(screen.getByText('Database: no database files were found, so none were checked.')).toBeInTheDocument()
  })
})

describe('TestPanel', () => {
  it('never calls tests passed when nothing was executed', () => {
    render(<TestPanel report={report()} />)
    expect(screen.getByText('Nothing was executed')).toBeInTheDocument()
    expect(screen.getByText('The tests were not run.')).toBeInTheDocument()
    expect(screen.queryByText('Passed', { selector: '.status-label' })).toBeNull()
    expect(screen.getAllByText('Not run', { selector: '.status-label' }).length).toBeGreaterThan(2)   // the status and each test
  })

  it('shows real results from the sandbox: counts, failures with their message and the sandbox that ran them', () => {
    render(<TestPanel report={report({
      status: 'failed', reason: '1 test(s) failed.', executed: true, passed: 1, failed: 1, unexecuted: 0, exit_code: 1, duration_s: 0.25, sandbox: 'docker: aether-sandbox:py3',
      tests: [{ id: 'test_a.A.test_ok', outcome: 'passed', message: '' }, { id: 'test_a.A.test_bad', outcome: 'failed', message: 'AssertionError: 1 != 2' }],
      stderr_tail: 'FAILED (failures=1)',
    })} />)
    expect(screen.getByText('Run in an isolated sandbox with no network')).toBeInTheDocument()
    expect(screen.getByText('Not every test passed.')).toBeInTheDocument()
    expect(screen.getByText('docker: aether-sandbox:py3')).toBeInTheDocument()
    expect(screen.getByText('AssertionError: 1 != 2')).toBeInTheDocument()
    expect(screen.getByText(/FAILED \(failures=1\)/)).toBeInTheDocument()
    expect(within(screen.getByRole('table', { name: 'Test results' })).getByText('Failed')).toBeInTheDocument()
  })

  it('shows a clean pass', () => {
    render(<TestPanel report={report({ status: 'passed', reason: 'All 1 executed tests passed.', executed: true, passed: 1, unexecuted: 0, sandbox: 'docker: x',
      tests: [{ id: 'test_a.A.test_ok', outcome: 'passed', message: '' }] })} />)
    expect(screen.getByText('Passed', { selector: '.status-tonal .status-label' })).toBeInTheDocument()
    expect(screen.queryByText('The tests were not run.')).toBeNull()
  })
})
