import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useParams } from 'react-router'
import { addMessage, getTicket, listCustomers } from '../api'
import { StatusBadge } from '../components/StatusBadge'
import { Timeline } from '../components/Timeline'
import { formatRunStats, formatTime, shortId } from '../format'
import { useRunEvents } from '../useRunEvents'

const ACTIVE_RUN = new Set(['queued', 'running', 'awaiting_approval'])

function ReplyBox({ ticketId, disabled }: { ticketId: string; disabled: boolean }) {
  const queryClient = useQueryClient()
  const [content, setContent] = useState('')
  const send = useMutation({
    mutationFn: () => addMessage(ticketId, content.trim()),
    onSuccess: () => {
      setContent('')
      return queryClient.invalidateQueries({ queryKey: ['ticket', ticketId] })
    },
  })
  const submit = (e: FormEvent) => {
    e.preventDefault()
    send.mutate()
  }

  return (
    <form className="stack" onSubmit={submit}>
      <textarea
        aria-label="Reply"
        rows={3}
        value={content}
        onChange={(e) => setContent(e.target.value)}
        placeholder={disabled ? 'A run is in progress' : 'Reply as the customer'}
        disabled={disabled}
      />
      {send.isError && <p className="error-text">{send.error.message}</p>}
      <button type="submit" className="primary" disabled={disabled || send.isPending || content.trim() === ''}>
        Send
      </button>
    </form>
  )
}

export function TicketPage() {
  const { id = '' } = useParams()
  const ticket = useQuery({
    queryKey: ['ticket', id],
    queryFn: () => getTicket(id),
    refetchInterval: (query) => {
      const run = query.state.data?.latest_run
      return run && ACTIVE_RUN.has(run.status) ? 2000 : false
    },
  })
  const customers = useQuery({ queryKey: ['customers'], queryFn: listCustomers })
  const run = ticket.data?.latest_run ?? undefined
  const events = useRunEvents(run?.id, run?.status)

  if (ticket.isError) return <p className="error-text">{ticket.error.message}</p>
  if (!ticket.data) return <p className="muted">Loading</p>
  const customer = customers.data?.find((c) => c.id === ticket.data.customer_id)
  const runActive = run !== undefined && ACTIVE_RUN.has(run.status)

  return (
    <>
      <div className="section-head">
        <div>
          <Link to="/tickets" className="muted">Tickets</Link>
          <h1>{ticket.data.subject}</h1>
          <p className="muted">
            {customer ? `${customer.name} <${customer.email}>` : ''} <span className="mono">{shortId(ticket.data.id)}</span>
          </p>
        </div>
        <StatusBadge status={ticket.data.status} />
      </div>
      <div className="split">
        <section className="stack">
          <ol className="messages">
            {ticket.data.messages.map((m) => (
              <li key={m.id} className={`message message-${m.role}`}>
                <div className="message-meta">
                  <strong>{m.role}</strong>
                  <time className="muted">{formatTime(m.created_at)}</time>
                </div>
                <p>{m.content}</p>
              </li>
            ))}
          </ol>
          <ReplyBox ticketId={id} disabled={runActive} />
        </section>
        <aside className="panel">
          <div className="section-head">
            <h2>Run</h2>
            {run && <StatusBadge status={run.status} />}
          </div>
          {run && <p className="muted run-stats">{formatRunStats(run)}</p>}
          {run?.error && <p className="error-text">{run.error}</p>}
          <Timeline events={events} />
        </aside>
      </div>
    </>
  )
}
