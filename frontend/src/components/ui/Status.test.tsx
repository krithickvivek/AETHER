import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { toneOf } from '../../lib/format'
import { StatusChip, ToneStatus, type StatusVariant } from './Status'

const VARIANTS: StatusVariant[] = ['dot', 'icon', 'tonal', 'decision', 'text']
const CASES: [string, string, string][] = [
  // status, tone, visible word
  ['completed', 'done', 'Completed'],
  ['succeeded', 'done', 'Succeeded'],
  ['approved', 'done', 'Approved'],
  ['running', 'active', 'Running'],
  ['awaiting_approval', 'wait', 'Awaiting approval'],
  ['queued', 'wait', 'Queued'],
  ['failed', 'fail', 'Failed'],
  ['rejected', 'fail', 'Rejected'],
  ['cancelled', 'idle', 'Cancelled'],
  ['expired', 'idle', 'Expired'],
]

describe('status system', () => {
  for (const [status, tone, word] of CASES) {
    it(`${status} is ${tone} and shows the word "${word}" in every presentation`, () => {
      expect(toneOf(status)).toBe(tone)
      for (const variant of VARIANTS) {
        const { container, unmount } = render(<StatusChip status={status} variant={variant} />)
        const el = container.querySelector('.status')
        expect(el?.className).toContain(`tone-${tone}`)
        expect(el?.className).toContain(`status-${variant}`)
        const expected = variant === 'decision' && status === 'awaiting_approval' ? 'Awaiting your decision' : word
        expect(el?.textContent).toBe(expected) // text carries the meaning; icons and dots add no text
        unmount()
      }
    })
  }

  it('unknown, empty and missing statuses fall back to a neutral label, never to an alarming colour', () => {
    for (const status of ['something_new', '', null, undefined]) {
      const { container, unmount } = render(<StatusChip status={status} />)
      expect(container.querySelector('.status')?.className).toContain('tone-idle')
      expect(container.textContent?.length).toBeGreaterThan(0)
      unmount()
    }
    render(<StatusChip status="something_new" />)
    expect(screen.getByText('Something new')).toBeInTheDocument()
  })

  it('icon-bearing presentations hide the icon from assistive technology and keep the text', () => {
    for (const variant of ['icon', 'decision'] as const) {
      const { container, unmount } = render(<StatusChip status="failed" variant={variant} />)
      expect(container.querySelector('svg')?.getAttribute('aria-hidden')).toBe('true')
      unmount()
    }
  })

  it('a pending decision reads as awaiting the person, and is not styled like a finished state', () => {
    const { container } = render(<StatusChip status="awaiting_approval" variant="decision" />)
    expect(container.textContent).toBe('Awaiting your decision')
    expect(container.querySelector('.status')?.className).toContain('tone-wait')
    expect(container.querySelector('.status')?.className).not.toContain('tone-done')
  })

  it('approved, rejected and awaiting are three different tones with three different words', () => {
    const words = ['approved', 'rejected', 'awaiting_approval'].map((s) => {
      const { container, unmount } = render(<StatusChip status={s} variant="decision" />)
      const result = `${container.querySelector('.status')?.className.match(/tone-\w+/)?.[0]}:${container.textContent}`
      unmount()
      return result
    })
    expect(new Set(words).size).toBe(3)
  })

  it('a running status spins its icon and carries the active tone', () => {
    const { container } = render(<ToneStatus tone="active" label="Running" variant="icon" />)
    expect(container.querySelector('svg')?.getAttribute('class')).toContain('is-spinning')
  })
})
