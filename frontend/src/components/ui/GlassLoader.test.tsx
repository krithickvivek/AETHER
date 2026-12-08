import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { LoadingBlock } from './States'
import { GlassLoader } from './GlassLoader'

describe('the AETHER loader', () => {
  it('is announced as a status with the name of what is loading', () => {
    render(<LoadingBlock label="Loading workflow" />)
    expect(screen.getByRole('status', { name: 'Loading workflow' })).toBeInTheDocument()
    expect(screen.getByText('Loading')).toBeInTheDocument()
  })
  it('stays silent for screen readers when it is only decoration', () => {
    render(<GlassLoader pill="Opening" label="Planning" card announce={false} />)
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.getByText('Planning')).toBeInTheDocument()
  })
})
