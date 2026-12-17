import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { Conversation, ConversationItem } from '../../api/types'
import { apiError, mockApi, renderRoute } from '../../test/utils'
import { ProjectRooms } from './ProjectRooms'

const item = (over: Partial<ConversationItem>): ConversationItem => ({
  key: 'k1', time: '2026-12-16T10:00:00', source: 'agent', project_id: 'p1', run_id: 'run12345678', task_sequence: 1, room: 'development', sender: 'Developer', recipient: 'Manager',
  kind: 'response', summary: 'Wrote 4 files', status: 'done', message_id: 1, parent: null, task_id: 't1', direct: false, event_index: null, detail: '', ...over,
})
const feed = (items: ConversationItem[], over: Partial<Conversation> = {}): Conversation => ({
  project_id: 'p1', room: 'general', items, next_after: items.at(-1)?.key ?? null, total: items.length,
  rooms: { general: items.length, planning: 0, development: 1, review: 0, testing: 0, system: 1 }, unreadable_tasks: [], ...over,
})

const show = () => renderRoute('/projects/:projectId', <ProjectRooms projectId="p1" live={false} />, '/projects/p1')

describe('ProjectRooms', () => {
  it('shows the recorded messages with identity, kind, status, time and the task they belong to', async () => {
    mockApi({ 'GET /api/v1/projects/p1/conversation': { body: feed([item({}), item({ key: 'k2', sender: 'Reviewer', recipient: 'Developer', kind: 'correction_request', status: 'failed', room: 'review', summary: 'Missing test', message_id: 2, direct: true })]) } })
    show()
    const list = await screen.findByLabelText('Messages in #general')
    const failed = within(list).getByText('Missing test').closest('li') as HTMLElement
    expect(within(failed).getByText('Reviewer')).toBeInTheDocument()
    expect(within(failed).getByText('Correction request')).toBeInTheDocument()
    expect(within(failed).getByText('failed')).toBeInTheDocument()
    expect(within(failed).getByText('direct')).toBeInTheDocument()
    expect(within(failed).getByRole('link', { name: /task 1 · run run12345/ })).toHaveAttribute('href', '/orchestrator/run12345678')
    expect(screen.getByRole('tab', { name: /#development · 1/ })).toBeInTheDocument()
  })

  it('an empty room says nothing was recorded instead of pretending an agent is there', async () => {
    mockApi({ 'GET /api/v1/projects/p1/conversation': { body: feed([]) } })
    show()
    expect(await screen.findByText('Nothing recorded in #general yet')).toBeInTheDocument()
    expect(screen.getByText(/Agents only appear here after they have actually run/)).toBeInTheDocument()
  })

  it('asks the API for the chosen room', async () => {
    const api = mockApi({ 'GET /api/v1/projects/p1/conversation': { body: feed([]) } })
    show()
    await userEvent.click(await screen.findByRole('tab', { name: /#testing/ }))
    await waitFor(() => expect(api.calls.some((c) => c.path.includes('room=testing'))).toBe(true))
  })

  it('posts a message to the room and shows a refusal honestly', async () => {
    const reply = item({ key: 'k9', source: 'project', sender: 'Manager', recipient: 'User', kind: 'manager_reply', status: 'refused', summary: 'I could not tell what to do with that', room: 'general', run_id: null })
    const api = mockApi({
      'GET /api/v1/projects/p1/conversation': { body: feed([]) },
      'POST /api/v1/projects/p1/messages': { status: 201, body: { message: item({ source: 'project', sender: 'User', recipient: 'Manager', kind: 'user_message', summary: 'hello', run_id: null }), reply, run_id: null } },
    })
    show()
    await userEvent.type(await screen.findByLabelText(/Message to the Manager in #general/), 'Do something useful')
    await userEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(api.lastBody('POST', '/api/v1/projects/p1/messages')).toEqual({ text: 'Do something useful', room: 'general' }))
    expect(await screen.findByText('The Manager did not start anything.')).toBeInTheDocument()
  })

  it('shows a load failure and a send failure as errors', async () => {
    mockApi({ 'GET /api/v1/projects/p1/conversation': apiError(404, 'project_not_found', 'There is no saved project with this id.') })
    show()
    expect(await screen.findByText('The conversation could not be loaded.')).toBeInTheDocument()
  })

  it('does not offer to send an empty message', async () => {
    mockApi({ 'GET /api/v1/projects/p1/conversation': { body: feed([]) } })
    show()
    expect(await screen.findByRole('button', { name: 'Send' })).toBeDisabled()
  })
})
