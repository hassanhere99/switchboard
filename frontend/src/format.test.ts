import { describe, expect, it } from 'vitest'
import { formatMoney } from './format'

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
