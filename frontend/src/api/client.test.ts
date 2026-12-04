import { describe, expect, it, vi } from 'vitest'
import { api, ApiError, request } from './client'
import { apiError, mockApi } from '../test/utils'

describe('api client', () => {
  it('parses a successful JSON response and uses the /api/v1 prefix', async () => {
    const mock = mockApi({ 'GET /api/v1/health': { body: { status: 'ok' } } })
    await expect(api.health()).resolves.toEqual({ status: 'ok' })
    expect(mock.calls[0]?.path).toBe('/api/v1/health')
  })

  it('sends JSON bodies and encodes path parts', async () => {
    const mock = mockApi({
      'POST /api/v1/runs': { status: 202, body: { job_id: 'j' } },
      'GET /api/v1/runs/a%20b/files/content?path=dir%2Ffile%20name.py': { body: { path: 'dir/file name.py' } },
    })
    await api.createRun({ requirement: 'x', planner: 'rule' })
    expect(mock.lastBody('POST', '/api/v1/runs')).toEqual({ requirement: 'x', planner: 'rule' })
    await expect(api.fileContent('a b', 'dir/file name.py')).resolves.toEqual({ path: 'dir/file name.py' })
  })

  it('turns an API error body into an ApiError with code, message and details', async () => {
    mockApi({ 'POST /api/v1/runs': apiError(429, 'too_many_jobs', 'Too many jobs are running.', { n: 2 }) })
    const error = await api.createRun({ requirement: 'x' }).catch((caught: unknown) => caught)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 429, code: 'too_many_jobs', message: 'Too many jobs are running.', details: { n: 2 } })
    expect((error as ApiError).unreachable).toBe(false)
  })

  it('returns undefined for 204 (DELETE /history)', async () => {
    mockApi({ 'DELETE /api/v1/history': { status: 204 } })
    await expect(api.clearHistory()).resolves.toBeUndefined()
  })

  it('reports an unreachable API (network failure) clearly', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch') }))
    const error = await request('/health').catch((caught: unknown) => caught)
    expect(error).toMatchObject({ status: 0, code: 'unreachable' })
    expect((error as ApiError).unreachable).toBe(true)
  })

  it('reports a timeout as its own error', async () => {
    vi.stubGlobal('fetch', vi.fn((_url: string, init?: RequestInit) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
    })))
    const error = await request('/slow', { timeoutMs: 20 }).catch((caught: unknown) => caught)
    expect(error).toMatchObject({ status: 0, code: 'timeout' })
  })

  it('keeps a generic message when an error response is not JSON', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('<html>bad gateway</html>', { status: 502 })))
    const error = await request('/health').catch((caught: unknown) => caught)
    expect(error).toMatchObject({ status: 502, code: 'http_error' })
  })

  it('builds the plan download address without calling the API', () => {
    expect(api.planDownloadUrl('abc')).toBe('/api/v1/runs/abc/plan.md')
  })
})
