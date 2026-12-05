import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router'
import { createTicket, listCustomers, listTickets, type TicketStatus } from '../api'
import { StatusBadge } from '../components/StatusBadge'
import { formatTime, shortId } from '../format'

const STATUSES: TicketStatus[] = ['open', 'awaiting_approval', 'escalated', 'resolved', 'failed']

function NewTicketForm() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const customers = useQuery({ queryKey: ['customers'], queryFn: listCustomers })
  const [email, setEmail] = useState('')
  const [subject, setSubject] = useState('')
  const [message, setMessage] = useState('')
  const create = useMutation({
    mutationFn: createTicket,
    onSuccess: ({ ticket }) => {
      void queryClient.invalidateQueries({ queryKey: ['tickets'] })
      void navigate(`/tickets/${ticket.id}`)
    },
  })

  const submit = (e: FormEvent) => {
    e.preventDefault()
    create.mutate({ customer_email: email, subject: subject.trim(), message: message.trim() })
  }

  return (
    <form className="panel stack" onSubmit={submit}>
      <h2>New ticket</h2>
      <label>
        Customer
        <select value={email} onChange={(e) => setEmail(e.target.value)} required>
          <option value="" disabled>
            Select a customer
          </option>
          {customers.data?.map((c) => (
            <option key={c.id} value={c.email}>
              {c.name} ({c.plan})
            </option>
          ))}
        </select>
      </label>
      <label>
        Subject
        <input value={subject} onChange={(e) => setSubject(e.target.value)} required />
      </label>
      <label>
        Message
        <textarea value={message} onChange={(e) => setMessage(e.target.value)} rows={5} required />
      </label>
      {create.isError && <p className="error-text">{create.error.message}</p>}
      <button type="submit" className="primary" disabled={create.isPending}>
        Create ticket
      </button>
    </form>
  )
}

export function TicketsPage() {
  const [status, setStatus] = useState<TicketStatus | ''>('')
  const customers = useQuery({ queryKey: ['customers'], queryFn: listCustomers })
  const tickets = useQuery({
    queryKey: ['tickets', status],
    queryFn: () => listTickets(status || undefined),
    refetchInterval: 5000,
  })
  const names = new Map(customers.data?.map((c) => [c.id, c.name]))

  return (
    <div className="split">
      <section>
        <div className="section-head">
          <h1>Tickets</h1>
          <select aria-label="Status filter" value={status} onChange={(e) => setStatus(e.target.value as TicketStatus | '')}>
            <option value="">All statuses</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {s.replace('_', ' ')}
              </option>
            ))}
          </select>
        </div>
        {tickets.isError && <p className="error-text">{tickets.error.message}</p>}
        {tickets.data?.length === 0 && <p className="muted">No tickets.</p>}
        {tickets.data && tickets.data.length > 0 && (
          <table>
            <thead>
              <tr>
                <th>Subject</th>
                <th>Customer</th>
                <th>Status</th>
                <th>Created</th>
                <th>Id</th>
              </tr>
            </thead>
            <tbody>
              {tickets.data.map((t) => (
                <tr key={t.id}>
                  <td>
                    <Link to={`/tickets/${t.id}`}>{t.subject}</Link>
                  </td>
                  <td>{names.get(t.customer_id) ?? '-'}</td>
                  <td>
                    <StatusBadge status={t.status} />
                  </td>
                  <td className="muted">{formatTime(t.created_at)}</td>
                  <td className="mono muted">{shortId(t.id)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
      <aside>
        <NewTicketForm />
      </aside>
    </div>
  )
}
