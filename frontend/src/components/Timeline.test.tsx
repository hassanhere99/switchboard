import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'
import type { RunEvent, RunEventBody } from '../events'
import { Timeline } from './Timeline'

const bodies: RunEventBody[] = [
  { type: 'run.started', payload: { attempt: 1 } },
  { type: 'agent.routed', payload: { route: 'billing', reason: 'customer asks for a refund' } },
  { type: 'tool.called', payload: { tool: 'issue_refund', args: { order_id: 'o-1', amount_cents: 7500 }, tool_call_id: 'c1' } },
  { type: 'approval.requested', payload: { approval_id: 'a1', action: 'issue_refund', payload: { amount_cents: 7500 } } },
  { type: 'approval.decided', payload: { approval_id: 'a1', approved: false, reason: 'outside policy' } },
  { type: 'run.resumed', payload: { attempt: 1 } },
  { type: 'tool.result', payload: { tool: 'issue_refund', tool_call_id: 'c1', ok: true, summary: 'Rejected by operator' } },
  { type: 'message.created', payload: { message_id: 'm1', role: 'agent' } },
  { type: 'run.completed', payload: { status: 'succeeded' } },
  { type: 'run.failed', payload: { error: 'boom' } },
]
const events: RunEvent[] = bodies.map((body, i) => ({ ...body, id: i + 1, created_at: '2026-01-01T10:00:00Z' }))

function row(type: string): ReturnType<typeof within> {
  return within(document.querySelector<HTMLElement>(`[data-event="${type}"]`)!)
}

describe('Timeline', () => {
  it('renders every event type in order', () => {
    render(<MemoryRouter><Timeline events={events} /></MemoryRouter>)
    const types = Array.from(document.querySelectorAll('[data-event]')).map((el) => el.getAttribute('data-event'))
    expect(types).toEqual(bodies.map((b) => b.type))
  })

  it('shows what each event says', () => {
    render(<MemoryRouter><Timeline events={events} /></MemoryRouter>)
    expect(row('agent.routed').getByText('billing')).toBeInTheDocument()
    expect(row('agent.routed').getByText('customer asks for a refund')).toBeInTheDocument()
    expect(row('tool.called').getByText('$75.00')).toBeInTheDocument()
    expect(row('approval.requested').getByText(/\$75\.00/)).toBeInTheDocument()
    expect(row('approval.requested').getByRole('link')).toHaveAttribute('href', '/approvals')
    expect(row('approval.decided').getByText('Rejected')).toBeInTheDocument()
    expect(row('approval.decided').getByText('outside policy')).toBeInTheDocument()
    expect(row('tool.result').getByText('Rejected by operator')).toBeInTheDocument()
    expect(row('message.created').getByText('Reply sent')).toBeInTheDocument()
    expect(row('run.completed').getByText('Run completed')).toBeInTheDocument()
    expect(row('run.failed').getByText('boom')).toBeInTheDocument()
  })

  it('says so when there are no events', () => {
    render(<Timeline events={[]} />)
    expect(screen.getByText('No events yet.')).toBeInTheDocument()
  })
})
