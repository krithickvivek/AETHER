import { screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { Analysis, SnapshotContext } from '../../api/types'
import { apiError, mockApi, renderRoute } from '../../test/utils'
import { SnapshotContextPanel } from './SnapshotContextPanel'
import { UnderstandingPanel } from './UnderstandingPanel'

const context = (over: Partial<SnapshotContext> = {}): SnapshotContext => ({
  run_id: 'r1', project_id: 'p1', snapshot_id: 's0123456789a', manifest_hash: 'ab'.repeat(32), intent: 'explain', answerable: true,
  answer: {
    kind: 'project', title: 'How this project is put together',
    sections: [{ heading: 'Components and how they relate', items: [
      { text: 'app/api/ imports from app/services (2×)', basis: 'observed', evidence: [{ path: 'app/api/parcels.py', line: 3 }] },
      { text: 'app/services: Business logic (by folder name)', basis: 'inferred', evidence: [] },
    ] }],
  },
  relevant_files: [{ path: 'app/services/tracking.py', why: '“tracking” is in its file name', score: 3, evidence: [{ path: 'app/services/tracking.py', line: 1 }] }],
  limitations: ['This answer was assembled from static inspection of the snapshot’s files (no AI model was used and nothing was run).'], matched_terms: ['tracking'],
  integrity: { checked: 12, ok: true, problems: [] },
  source: 'accepted snapshot; assembled by static inspection; no AI model was used and nothing was run; the original folder was not read',
  ...over,
})

const route = (response: { status?: number; body?: unknown }) => mockApi({ 'GET /api/v1/runs/r1/snapshot-context': response })

describe('SnapshotContextPanel', () => {
  it('shows the run, project and snapshot ids, labels every statement and cites its file', async () => {
    route({ body: context() })
    renderRoute('/planning/:runId', <SnapshotContextPanel runId="r1" />, '/planning/r1')
    const panel = await screen.findByLabelText('Answer from the project snapshot')
    expect(within(panel).getByText('p1')).toBeInTheDocument()
    expect(within(panel).getByText('s0123456789a')).toBeInTheDocument()
    expect(within(panel).getByText('integrity verified (12 files)')).toBeInTheDocument()
    expect(within(panel).getByText(/the original folder was not read/)).toBeInTheDocument()
    const observed = within(panel).getByText(/app\/api\/ imports from/).closest('li') as HTMLElement
    expect(within(observed).getByText('observed')).toBeInTheDocument()
    expect(within(observed).getByText('app/api/parcels.py:3')).toBeInTheDocument()
    const inferred = within(panel).getByText(/Business logic \(by folder name\)/).closest('li') as HTMLElement
    expect(within(inferred).getByText('inferred')).toBeInTheDocument()
    expect(within(panel).getByText('app/services/tracking.py')).toBeInTheDocument()
  })

  it('does not pretend a request was carried out when AETHER cannot do it yet', async () => {
    route({ body: context({ intent: 'extend_existing', answerable: false, answer: null, limitations: ['AETHER cannot yet change code, fix bugs or run it to reproduce a problem: that needs an agent (planned, Mission 2.7).'] }) })
    renderRoute('/planning/:runId', <SnapshotContextPanel runId="r1" />, '/planning/r1')
    expect(await screen.findByText('AETHER has not carried this out.')).toBeInTheDocument()
    expect(screen.getByText(/cannot yet change code/)).toBeInTheDocument()
    expect(screen.queryByText('How this project is put together')).toBeNull()
  })

  it('labels a review: potential issues are never presented as confirmed bugs, and each cites its line', async () => {
    route({ body: context({ intent: 'review', mode: 'review', answer: {
      kind: 'review', title: 'Review of the project',
      sections: [
        { heading: 'Potential issues (1 match; none confirmed)', items: [
          { text: 'A bare except clause. Observed: x. Potential issue: hides errors (confidence medium; not confirmed).', basis: 'inferred', label: 'potential issue', evidence: [{ path: 'app/util.py', line: 10 }] }] },
        { heading: 'Other confirmed observations', items: [{ text: '1 unfinished-work marker.', basis: 'observed', label: 'confirmed observation', evidence: [{ path: 'app/util.py', line: 25 }] }] },
        { heading: 'Not analysed', items: [{ text: 'Ruby: 1 file(s) recognised but not analysed.', basis: 'observed', label: 'not analysed', evidence: [] }] },
      ],
    } }) })
    renderRoute('/planning/:runId', <SnapshotContextPanel runId="r1" />, '/planning/r1')
    const panel = await screen.findByLabelText('Answer from the project snapshot')
    const issue = within(panel).getByText(/A bare except clause/).closest('li') as HTMLElement
    expect(within(issue).getByText('potential issue')).toBeInTheDocument()
    expect(within(issue).getByText('app/util.py:10')).toBeInTheDocument()
    expect(within(panel).getByText('confirmed observation')).toBeInTheDocument()
    expect(within(panel).getByText('not analysed')).toBeInTheDocument()
    expect(within(panel).queryByText(/confirmed bug/)).toBeNull()
  })

  it('reports a refused snapshot instead of showing anything', async () => {
    route(apiError(422, 'snapshot_damaged', 'The snapshot is damaged or no longer matches its manifest.'))
    renderRoute('/planning/:runId', <SnapshotContextPanel runId="r1" />, '/planning/r1')
    expect(await screen.findByText("The project's snapshot could not be used.")).toBeInTheDocument()
    expect(screen.getByText(/no longer matches its manifest/)).toBeInTheDocument()
  })
})

describe('UnderstandingPanel with a snapshot', () => {
  const analysis = (answerable: boolean): Analysis => ({
    intent: 'explain', confidence: 0.9, evidence: [], target: 'existing', artifacts: [], features: [], requirements: [], languages: [], assumptions: [], open_questions: [],
    follow_up: { decision: 'continue', project_id: 'p1', score: 1, evidence: [] },
    capability: { executable: false, answerable, route: null, limitation: '', next_steps: [], caveats: [], routes: [] },
    snapshot: { project_id: 'p1', snapshot_id: 's0123456789a', manifest_hash: 'cd'.repeat(32) }, refusal: null, source: 'rules', model_opinion: null,
  })

  it('says the request is answered from the snapshot, not that it cannot be done', () => {
    renderRoute('/x', <UnderstandingPanel analysis={analysis(true)} />, '/x')
    expect(screen.getByText("AETHER answers this from the project's snapshot.")).toBeInTheDocument()
    expect(screen.queryByText('AETHER cannot do this yet.')).toBeNull()
    expect(screen.getByText('s0123456789a')).toBeInTheDocument()
  })
})
