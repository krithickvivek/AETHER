import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { VerificationSettings } from '../../api/types'
import { apiError, config, health, mockApi, renderApp, type Routes_ } from '../../test/utils'

const settings = (over: Partial<VerificationSettings> = {}): VerificationSettings => ({
  value: 'off', source: 'default', pinned: false, environment_value: null, saved_value: null, problem: null, writable: true,
  choices: [
    { key: 'off', label: 'Off', description: 'Plan and build only.', available: true, caveat: null },
    { key: 'review', label: 'Review', description: 'The Reviewer checks the files.', available: true, caveat: null },
    { key: 'review+test', label: 'Review and test', description: 'Adds the Tester.', available: false, caveat: 'No usable sandbox: tests are found but not run.' },
  ],
  sandbox: { engine: 'off', image: null, usable: false, reason: 'No sandbox is configured.' }, ...over,
})
const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() }, 'GET /api/v1/config': { body: config() },
  'GET /api/v1/settings/verification': { body: settings() }, ...over,
})
const group = () => screen.findByRole('radiogroup', { name: 'Verification' })

describe('Verification setting', () => {
  it('shows the current mode, its source and what each choice does', async () => {
    mockApi(base())
    renderApp('/settings')
    const choices = within(await group())
    expect(choices.getByRole('radio', { name: 'Off' })).toBeChecked()
    expect(screen.getByText(/Not set: the default \(off\) applies/)).toBeInTheDocument()
    expect(screen.getByText('The Reviewer checks the files.')).toBeInTheDocument()
    expect(screen.getByText('No sandbox')).toBeInTheDocument()
  })

  it('saves a choice with a PUT and shows the result the API returns', async () => {
    const api = mockApi(base({ 'PUT /api/v1/settings/verification': ({ body }) => ({ body: settings({ value: (body as { value: 'review' }).value, source: 'saved', saved_value: 'review' }) }) }))
    renderApp('/settings')
    await userEvent.click(within(await group()).getByRole('radio', { name: 'Review' }))
    await waitFor(() => expect(within(screen.getByRole('radiogroup', { name: 'Verification' })).getByRole('radio', { name: 'Review' })).toBeChecked())
    expect(api.lastBody('PUT', '/api/v1/settings/verification')).toEqual({ value: 'review' })
    expect(screen.getByText(/Saved from this page/)).toBeInTheDocument()
    expect(screen.getByText(/a build already running keeps the mode it started with/)).toBeInTheDocument()
  })

  it('is locked and says why when the environment variable decides', async () => {
    const api = mockApi(base({ 'GET /api/v1/settings/verification': { body: settings({ value: 'review+test', source: 'environment', pinned: true, environment_value: 'review+test', saved_value: 'review', writable: false }) } }))
    renderApp('/settings')
    const choices = within(await group())
    expect(choices.getByRole('radio', { name: 'Review and test' })).toBeChecked()
    expect(choices.getByRole('radio', { name: 'Off' })).toBeDisabled()
    expect(screen.getByText('Pinned by the environment.')).toBeInTheDocument()
    expect(screen.getByText(/A saved value \(review\) is kept/)).toBeInTheDocument()
    await userEvent.click(choices.getByRole('radio', { name: 'Off' }))
    expect(api.count('PUT', '/api/v1/settings/verification')).toBe(0)
  })

  it('reports a refused save instead of pretending it worked', async () => {
    mockApi(base({ 'PUT /api/v1/settings/verification': apiError(503, 'settings_unwritable', 'The settings file could not be written.') }))
    renderApp('/settings')
    await userEvent.click(within(await group()).getByRole('radio', { name: 'Review' }))
    expect(await screen.findByText(/settings file could not be written/)).toBeInTheDocument()
    expect(within(screen.getByRole('radiogroup', { name: 'Verification' })).getByRole('radio', { name: 'Off' })).toBeChecked()
  })

  it('shows an ignored stored value as a warning', async () => {
    mockApi(base({ 'GET /api/v1/settings/verification': { body: settings({ problem: 'The settings file is damaged and was ignored.' }) } }))
    renderApp('/settings')
    await group()
    expect(await screen.findByText('A stored value was ignored.')).toBeInTheDocument()
  })
})
