import { describe, expect, it } from 'vitest'
import { buildTree, formatBytes, formatDuration, formatRelative, labelOf, plural, shortId, toneOf, truncate } from './format'

describe('status presentation', () => {
  it('maps backend statuses to tones', () => {
    expect(toneOf('completed')).toBe('done')
    expect(toneOf('running')).toBe('active')
    expect(toneOf('awaiting_approval')).toBe('wait')
    expect(toneOf('failed')).toBe('fail')
    expect(toneOf('interrupted')).toBe('fail')
    expect(toneOf('cancelled')).toBe('idle')
    expect(toneOf('something_new')).toBe('idle')
    expect(toneOf(null)).toBe('idle')
  })

  it('writes plain labels', () => {
    expect(labelOf('awaiting_approval')).toBe('Awaiting approval')
    expect(labelOf('completed')).toBe('Completed')
    expect(labelOf(undefined)).toBe('Unknown')
  })
})

describe('formatting', () => {
  it('formats durations and sizes', () => {
    expect(formatDuration(null)).toBe('—')
    expect(formatDuration(420)).toBe('420 ms')
    expect(formatDuration(2500)).toBe('2.5 s')
    expect(formatDuration(125_000)).toBe('2 min 5 s')
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes(2048)).toBe('2.0 kB')
  })

  it('formats relative time against a given now', () => {
    const now = new Date('2026-12-01T12:00:00')
    expect(formatRelative('2026-12-01T11:59:50', now)).toBe('just now')
    expect(formatRelative('2026-12-01T11:30:00', now)).toBe('30 min ago')
    expect(formatRelative('2026-12-01T09:00:00', now)).toBe('3 h ago')
    expect(formatRelative('not a date')).toBe('not a date')
  })

  it('shortens text safely', () => {
    expect(truncate('a   long\n text', 20)).toBe('a long text')
    expect(truncate('abcdefghij', 5)).toBe('abcd…')
    expect(shortId('0123456789abcdef')).toBe('01234567')
    expect(shortId(null)).toBe('—')
    expect(plural(1, 'file')).toBe('1 file')
    expect(plural(3, 'file')).toBe('3 files')
  })
})

describe('buildTree', () => {
  it('groups paths into folders, folders first', () => {
    const tree = buildTree(['calculator.py', 'tests/test_calculator.py', 'tests/__init__.py', 'README.md'])
    expect(tree.map((node) => node.name)).toEqual(['tests', 'calculator.py', 'README.md'].sort((a, b) => (a === 'tests' ? -1 : b === 'tests' ? 1 : a.localeCompare(b))))
    const folder = tree.find((node) => node.name === 'tests')
    expect(folder?.isFile).toBe(false)
    expect(folder?.children.map((node) => node.path)).toEqual(['tests/__init__.py', 'tests/test_calculator.py'])
  })
})
