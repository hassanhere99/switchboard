import { describe, expect, it } from 'vitest'
import type { Run } from './api'
import { formatDuration, formatMoney, formatRunStats } from './format'

describe('formatMoney', () => {
  it('formats cents as dollars', () => {
    expect(formatMoney(12345)).toBe('$123.45')
    expect(formatMoney(5)).toBe('$0.05')
    expect(formatMoney(100000)).toBe('$1,000.00')
  })

  it('uses the given currency', () => {
    expect(formatMoney(2500, 'EUR')).toBe('€25.00')
  })
})

describe('formatDuration', () => {
  it('uses milliseconds under a second and seconds above', () => {
    expect(formatDuration('2026-01-01T10:00:00.000Z', '2026-01-01T10:00:00.250Z')).toBe('250 ms')
    expect(formatDuration('2026-01-01T10:00:00Z', '2026-01-01T10:00:02.340Z')).toBe('2.3 s')
  })
})

describe('formatRunStats', () => {
  const run = {
    input_tokens: 1200,
    output_tokens: 345,
    cost_usd: 0.002117,
    started_at: '2026-01-01T10:00:00Z',
    finished_at: '2026-01-01T10:00:03Z',
  } as Run

  it('sums tokens and shows cost and duration', () => {
    expect(formatRunStats(run)).toBe('1,545 tokens · $0.0021 · 3.0 s')
  })

  it('leaves out the duration while the run is unfinished', () => {
    expect(formatRunStats({ ...run, finished_at: null })).toBe('1,545 tokens · $0.0021')
  })
})
