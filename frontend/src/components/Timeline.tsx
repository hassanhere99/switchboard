import { Link } from 'react-router'
import { Fragment, type ReactNode } from 'react'
import type { RunEvent } from '../events'
import { formatMoney } from '../format'
import { Payload } from './Payload'

function Row({ event, tone, title, children }: { event: RunEvent; tone: string; title: ReactNode; children?: ReactNode }) {
  const time = new Date(event.created_at).toLocaleTimeString(undefined, { hour12: false })
  return (
    <li className={`tl-item tl-${tone}`} data-event={event.type}>
      <span className="tl-dot" />
      <div className="tl-body">
        <div className="tl-title">
          <span>{title}</span>
          <time className="muted mono">{time}</time>
        </div>
        {children}
      </div>
    </li>
  )
}

function describe(event: RunEvent) {
  switch (event.type) {
    case 'run.started':
      return <Row event={event} tone="neutral" title={event.payload.attempt > 1 ? `Run started (attempt ${event.payload.attempt})` : 'Run started'} />
    case 'run.resumed':
      return <Row event={event} tone="neutral" title="Run resumed" />
    case 'agent.routed':
      return (
        <Row event={event} tone="accent" title={<>Routed to <strong>{event.payload.route}</strong></>}>
          <p className="muted">{event.payload.reason}</p>
        </Row>
      )
    case 'tool.called':
      return (
        <Row event={event} tone="accent" title={<>Called <span className="mono">{event.payload.tool}</span></>}>
          <Payload data={event.payload.args} />
        </Row>
      )
    case 'tool.result':
      return (
        <Row event={event} tone={event.payload.ok ? 'ok' : 'bad'} title={<><span className="mono">{event.payload.tool}</span> {event.payload.ok ? 'returned' : 'failed'}</>}>
          <p className="muted">{event.payload.summary}</p>
        </Row>
      )
    case 'approval.requested': {
      const amount = event.payload.payload.amount_cents
      return (
        <Row event={event} tone="warn" title={<>Approval requested: <span className="mono">{event.payload.action}</span>{typeof amount === 'number' && <> {formatMoney(amount)}</>}</>}>
          <Link to="/approvals">Review in approvals</Link>
        </Row>
      )
    }
    case 'approval.decided':
      return (
        <Row event={event} tone={event.payload.approved ? 'ok' : 'bad'} title={event.payload.approved ? 'Approved' : 'Rejected'}>
          {event.payload.reason && <p className="muted">{event.payload.reason}</p>}
        </Row>
      )
    case 'message.created':
      return <Row event={event} tone="accent" title="Reply sent" />
    case 'run.completed':
      return <Row event={event} tone="ok" title="Run completed" />
    case 'run.failed':
      return (
        <Row event={event} tone="bad" title="Run failed">
          <p className="error-text">{event.payload.error}</p>
        </Row>
      )
  }
}

export function Timeline({ events }: { events: RunEvent[] }) {
  if (events.length === 0) return <p className="muted">No events yet.</p>
  return (
    <ol className="timeline">
      {events.map((event) => (
        <Fragment key={event.id}>{describe(event)}</Fragment>
      ))}
    </ol>
  )
}
