import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { listApprovals } from '../api'
import { ApprovalForm } from '../components/ApprovalForm'
import { Payload } from '../components/Payload'
import { formatMoney, formatTime, shortId } from '../format'

export function ApprovalsPage() {
  const pending = useQuery({
    queryKey: ['approvals', 'pending'],
    queryFn: () => listApprovals('pending'),
    refetchInterval: 5000,
  })

  return (
    <section className="stack">
      <h1>Approvals</h1>
      {pending.isError && <p className="error-text">{pending.error.message}</p>}
      {pending.data?.length === 0 && <p className="muted">Nothing is waiting for approval.</p>}
      {pending.data?.map((a) => {
        const amount = a.payload.amount_cents
        return (
          <article key={a.id} className="panel approval">
            <div className="approval-head">
              <h2 className="mono">{a.action}</h2>
              {typeof amount === 'number' && <span className="amount mono">{formatMoney(amount)}</span>}
              <span className="muted">{formatTime(a.created_at)}</span>
              <Link to={`/tickets/${a.ticket_id}`} className="mono">
                ticket {shortId(a.ticket_id)}
              </Link>
            </div>
            <Payload data={a.payload} />
            <ApprovalForm approvalId={a.id} />
          </article>
        )
      })}
    </section>
  )
}
