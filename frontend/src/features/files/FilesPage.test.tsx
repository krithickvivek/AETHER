import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { apiError, config, entry, fileContent, fileList, health, history, mockApi, renderApp, type Routes_ } from '../../test/utils'

const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() },
  'GET /api/v1/config': { body: config() },
  'GET /api/v1/history': { body: history([entry({ run_status: 'completed', file_count: 2 })]) },
  'GET /api/v1/runs/r1/files': { body: fileList() },
  'GET /api/v1/runs/r1/files/content?path=calculator.py': { body: fileContent() },
  'GET /api/v1/runs/r1/files/content?path=tests%2Ftest_calculator.py': { body: fileContent({ path: 'tests/test_calculator.py', content: 'import unittest\n' }) },
  ...over,
})

describe('Files page', () => {
  it('shows the project tree and opens the first file with numbered lines', async () => {
    mockApi(base())
    renderApp('/files/r1')
    expect(await screen.findByText('def add(a, b):')).toBeInTheDocument()
    expect(screen.getByText('return a + b', { exact: false })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /tests/ })).toBeInTheDocument()
    expect(screen.getByText('Generated code has not been run.')).toBeInTheDocument()
    expect(screen.getByText('~/AETHER-projects/r1/workspace', { exact: false })).toBeInTheDocument()
  })

  it('opens another file through the API using only a recorded path', async () => {
    const mock = mockApi(base())
    renderApp('/files/r1?path=calculator.py')
    await screen.findByText('def add(a, b):')
    await userEvent.click(screen.getByRole('button', { name: /test_calculator\.py/ }))
    expect(await screen.findByText('import unittest')).toBeInTheDocument()
    expect(mock.count('GET', '/api/v1/runs/r1/files/content?path=tests%2Ftest_calculator.py')).toBe(1)
  })

  it('warns when a file changed after generation', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1/files/content?path=calculator.py': { body: fileContent({ changed: true, current_sha256: 'c'.repeat(64) }) } }))
    renderApp('/files/r1?path=calculator.py')
    expect(await screen.findByText('This file changed after it was generated.')).toBeInTheDocument()
  })

  it('reports a file that is no longer on disk', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1/files/content?path=calculator.py': { body: fileContent({ missing: true, content: null, changed: false }) } }))
    renderApp('/files/r1?path=calculator.py')
    expect(await screen.findByText('The file is no longer on disk.')).toBeInTheDocument()
  })

  it('shows the API refusal for a path it does not allow', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1/files/content?path=calculator.py': apiError(404, 'file_not_found', 'This run has no generated file with that path.') }))
    renderApp('/files/r1?path=calculator.py')
    expect(await screen.findByText('This file could not be shown.')).toBeInTheDocument()
    expect(screen.getByText('This run has no generated file with that path.')).toBeInTheDocument()
  })

  it('says so when a run has no files', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1/files': { body: fileList({ files: [], workspace: null }) } }))
    renderApp('/files/r1')
    expect(await screen.findByText('This run has no files')).toBeInTheDocument()
  })

  it('selects the newest project with files when none is chosen', async () => {
    mockApi(base())
    renderApp('/files')
    await waitFor(() => expect(screen.getByText('def add(a, b):')).toBeInTheDocument())
  })

  it('shows an empty state when nothing has been generated', async () => {
    mockApi(base({ 'GET /api/v1/history': { body: history([entry({ run_status: 'awaiting_approval' })]) } }))
    renderApp('/files')
    expect(await screen.findByText('No generated projects yet')).toBeInTheDocument()
  })
})
