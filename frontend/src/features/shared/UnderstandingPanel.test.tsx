import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ApiError } from '../../api/client'
import type { Analysis } from '../../api/types'
import { projectChoice, submitErrorText } from '../planning/PlanningPage'
import { UnderstandingPanel } from './UnderstandingPanel'

const base: Analysis = {
  intent: 'fix_defect', confidence: 0.82, evidence: ['“fix” means correcting a defect (the crash)'], target: 'existing', artifacts: [], features: [],
  requirements: [], languages: [], assumptions: [], open_questions: [],
  follow_up: { decision: 'continue', project_id: 'p1', score: 0.7, evidence: [] },
  capability: {
    executable: false, answerable: false, route: null, limitation: 'To debug existing code AETHER needs to read it, and it cannot yet: folder ingestion is not built.',
    next_steps: ['wait for folder ingestion'], caveats: [],
    routes: [{ key: 'inspect', label: 'Work on existing code', available: false, reason: 'AETHER cannot read existing code yet.' }],
  },
  refusal: 'x',
  source: 'rules', model_opinion: null,
}

describe('UnderstandingPanel', () => {
  it('shows the intent, the evidence and an honest limitation when AETHER cannot do the task', () => {
    render(<UnderstandingPanel analysis={base} />)
    expect(screen.getByText('Fix a problem')).toBeInTheDocument()
    expect(screen.getByText('82% sure')).toBeInTheDocument()
    expect(screen.getByText(/means correcting a defect/)).toBeInTheDocument()
    expect(screen.getByText('AETHER cannot do this yet.')).toBeInTheDocument()
    expect(screen.getByText(/folder ingestion is not built/)).toBeInTheDocument()
    expect(screen.getByText('wait for folder ingestion')).toBeInTheDocument()
  })

  it('says which route would be used when the task is executable', () => {
    const executable: Analysis = { ...base, intent: 'build_new', capability: { ...base.capability, executable: true, route: 'template', limitation: '', next_steps: [] } }
    render(<UnderstandingPanel analysis={executable} />)
    expect(screen.getByText(/using a tested template/)).toBeInTheDocument()
    expect(screen.queryByText('AETHER cannot do this yet.')).toBeNull()
  })
})

describe('UnderstandingPanel, model readings', () => {
  it('marks a reading that came from the local model and never presents it as final', () => {
    render(<UnderstandingPanel analysis={{ ...base, source: 'model', model_opinion: { intent: 'fix_defect', requirements: [], seconds: 1.2 } }} />)
    expect(screen.getByText("model's reading")).toBeInTheDocument()
  })

  it('names a request that is not about software', () => {
    render(<UnderstandingPanel analysis={{ ...base, intent: 'out_of_scope' }} />)
    expect(screen.getByText('Not a software request')).toBeInTheDocument()
  })
})

describe('submitErrorText', () => {
  it('explains an out-of-scope refusal without suggesting anything was started', () => {
    const error = new ApiError(422, 'out_of_scope', 'AETHER only does software engineering.', { evidence: ['nothing in the request is about software'] })
    const text = submitErrorText(error)
    expect(text.title).toMatch(/not a software request/i)
    expect(text.message).toMatch(/Nothing was started/)
  })

  it('turns a clarification request into a plain explanation that nothing was started', () => {
    const error = new ApiError(422, 'clarification_needed', 'x', { questions: ['What would you like AETHER to do?'] })
    const text = submitErrorText(error)
    expect(text.title).toMatch(/could not tell/)
    expect(text.message).toMatch(/Nothing was started/)
    expect(text.message).toMatch(/What would you like AETHER to do\?/)
  })
})

describe('projectChoice', () => {
  it('reads the candidates of a project_choice_required error and ignores other errors', () => {
    const asked = new ApiError(409, 'project_choice_required', 'x', { candidates: [{ project_id: 'a', name: 'A', score: 0.3 }] })
    expect(projectChoice(asked)).toEqual([{ project_id: 'a', name: 'A', score: 0.3 }])
    expect(projectChoice(new ApiError(409, 'run_busy', 'x'))).toBeNull()
    expect(projectChoice(new Error('x'))).toBeNull()
  })
})
